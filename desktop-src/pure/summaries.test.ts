import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { Card, TrailDecision, TrailFilters } from '../types/domain'
import {
  MAX_DETAIL_CHARS, MAX_HEADLINE_CHARS, MAX_NAME_CHARS, SUMMARY_OFF_LABEL, attentionSummaryOf, cardDisplayTitle, clipLine,
  collapsedUnitAttentionSubtitle, collapsedWorkstreamAttentionSubtitle, currentPanelSummary, enhanceCardCallouts, formatSlotModelLabel, panelAttentionSummary,
  matchesTrailQueryWithNames, rawDiagnostics, servedLine, summaryAt, trailWorkstreamLabel, unitActivePanels, unitGateSummary, unitPanelAttentionSummaries, workstreamNamesOf, unitDisplayTitle, unitStableKey, withNameSearch, workstreamDisplayName,
} from './summaries'
import { resolveUnitMergeGate } from './ci'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1131, numRuns: 100 } as const
const H = 'hold' + 'out'
const card = (o: Partial<Card> & { id?: string } = {}): Card => ({ id: 't_1', ...o }) as Card
const att = (headline: string, detail = 'Fix it and re-run the build.') => ({ headline, detail })

describe('constants', () => {
  test('length budgets match summaries/core.py', () => {
    expect([MAX_NAME_CHARS, MAX_HEADLINE_CHARS, MAX_DETAIL_CHARS]).toEqual([55, 80, 320])
    expect(SUMMARY_OFF_LABEL).toBe('Off (not configured)')
  })
})

describe('servedLine', () => {
  test('trims and accepts a clean single line up to the budget (code points)', () => {
    expect(servedLine('  Retry backoff  ', 55)).toBe('Retry backoff')
    expect(servedLine('a'.repeat(5), 5)).toBe('aaaaa')
    expect(servedLine('😀'.repeat(5), 5)).toBe('😀'.repeat(5))
    expect(servedLine('a b', 3)).toBe('a b')
  })
  test('rejects non-strings, blanks, overlong, multi-line, control and separator characters, and the barrier', () => {
    for (const v of [null, undefined, 3, true, {}, ['x'], '', '   ']) expect(servedLine(v, 55)).toBeNull()
    expect(servedLine('a'.repeat(6), 5)).toBeNull()
    for (const v of ['a\nb', 'a\tb', 'a\u0000b', 'a\u200bb', 'a\u00a0b', 'a\u2028b', `see ${H}/x`, 'HOLDOUT']) expect(servedLine(v, 55)).toBeNull()
  })
  test('property: a served line is trimmed, bounded and barrier-clean', () => {
    fc.assert(fc.property(fc.string({ maxLength: 70 }), s => {
      const out = servedLine(s, 55)
      return out === null || (out === out.trim() && out.length > 0 && [...out].length <= 55 && !/holdout/i.test(out) && !/[\n\t]/.test(out))
    }), FC)
  })
})

describe('formatSlotModelLabel', () => {
  test('the Summary slot reads Off until a model is configured', () => {
    expect(formatSlotModelLabel('summary', { source: 'off', provider: null, model: null })).toEqual({ text: SUMMARY_OFF_LABEL, off: true })
    expect(formatSlotModelLabel('summary', null)).toEqual({ text: SUMMARY_OFF_LABEL, off: true })
    expect(formatSlotModelLabel('summary', { source: 'off', model: 'x' })).toEqual({ text: SUMMARY_OFF_LABEL, off: true })
    expect(formatSlotModelLabel('summary', { source: 'auxiliary.factonio_summary', provider: 'openrouter', model: 'gemini' })).toEqual({ text: 'openrouter/gemini', off: false })
  })
  test('every other phase keeps the profile default label', () => {
    expect(formatSlotModelLabel('watchdog', { source: 'off' })).toEqual({ text: '(profile default)', off: false })
    expect(formatSlotModelLabel('define', undefined)).toEqual({ text: '(profile default)', off: false })
    expect(formatSlotModelLabel('define', { provider: 'a', model: 'b' })).toEqual({ text: 'a/b', off: false })
  })
})

describe('workstreamDisplayName', () => {
  test('reads a clean display_name of the workstream (own keys only)', () => {
    const ws = { acme: { display_name: ' OAuth token refresh ' }, bad: { display_name: `${H} plan` }, long: { display_name: 'x'.repeat(56) } }
    expect(workstreamDisplayName(ws, 'acme')).toBe('OAuth token refresh')
    expect(workstreamDisplayName(ws, 'bad')).toBeNull()
    expect(workstreamDisplayName(ws, 'long')).toBeNull()
    expect(workstreamDisplayName(ws, 'missing')).toBeNull()
    expect(workstreamDisplayName(ws, 'constructor')).toBeNull()
    expect(workstreamDisplayName(null, 'acme')).toBeNull()
    expect(workstreamDisplayName([], 'acme')).toBeNull()
  })
})

describe('unitStableKey', () => {
  const build = (id: string, created_at: number, o: Partial<Card> = {}) => card({ id, phase: 'implement', created_at, ...o })
  test('a stamped unit slug wins (from any delivery card)', () => {
    expect(unitStableKey({ kind: 'pr', repo: 'a/b', number: 3, cards: [build('t_b', 2), card({ id: 't_v', phase: 'verify-diff', unit: ' auth-unit ' })] })).toBe('unit:auth-unit')
    // A framing card's slug, a blank slug and a slug with whitespace never count.
    expect(unitStableKey({ cards: [card({ id: 't_d', phase: 'define', unit: 'spec' }), build('t_b', 1, { unit: 'two words' })] })).toBe('card:t_b')
    expect(unitStableKey({ cards: [build('t_b', 1, { unit: '  ' })] })).toBe('card:t_b')
    expect(unitStableKey({ cards: [build('t_b', 1, { unit: 'impl-slug' })] })).toBe('unit:impl-slug')
    expect(unitStableKey({ kind: 'pr', repo: 'a/b', number: 1, cards: [card({ id: 't_bb', phase: 'verify-blackbox', unit: 'bb-slug' })] })).toBe('unit:bb-slug')
  })
  test('else the earliest Build card id (ties keep list order)', () => {
    expect(unitStableKey({ kind: 'pr', repo: 'A/B', number: 7, cards: [build('t_late', 9), build('t_root', 1), card({ id: 't_v', phase: 'verify-diff', created_at: 0 })] })).toBe('card:t_root')
    expect(unitStableKey({ cards: [build('t_a', 4), build('t_b', 4)] })).toBe('card:t_a')
    expect(unitStableKey({ cards: [build('t_a', 5), build('t_b', 4)] })).toBe('card:t_b')
    expect(unitStableKey({ cards: [null, undefined, build('t_x', 2)] })).toBe('card:t_x')
  })
  test('else the PR or local branch of a unit with no Build card', () => {
    expect(unitStableKey({ kind: 'pr', repo: 'Acme/API', number: 12, cards: [] })).toBe('pr:acme/api#12')
    expect(unitStableKey({ kind: 'pr', repo: 'acme/api', number: 0, cards: [] })).toBeNull()
    expect(unitStableKey({ kind: 'pr', repo: '', number: 3, cards: [] })).toBeNull()
    expect(unitStableKey({ kind: 'local', repo: 'acme/api', number: 3, branch: 'feat/x', cards: [] })).toBe('local:feat/x')
    expect(unitStableKey({ kind: 'local', branch: 'feat x' })).toBeNull()
    expect(unitStableKey({ kind: 'card', branch: 'feat/x', repo: 'a/b', number: 2 })).toBeNull()
    expect(unitStableKey({ kind: 'pr', repo: 'a/b', number: 2, cards: [card({ id: 'bad id', phase: 'implement' })] })).toBe('pr:a/b#2')
  })
  test('property: the key is invariant across the pre-PR -> local branch -> PR lifecycle', () => {
    fc.assert(fc.property(fc.stringMatching(/^t_[a-z0-9]{1,8}$/), fc.integer({ min: 1, max: 999 }), (id, n) => {
      const cards = [build(id, 1)]
      const keys = [{ kind: 'card', cards }, { kind: 'local', branch: 'feat/x', cards }, { kind: 'pr', repo: 'acme/api', number: n, cards }].map(unitStableKey)
      return keys.every(k => k === `card:${id}`)
    }), FC)
  })
  test('canonical build / verify-code / verify-behavior phases key exactly like legacy implement / verify-diff / verify-blackbox', () => {
    const lifecycle = (cards: Card[]) => [{ kind: 'card', cards }, { kind: 'local', branch: 'feat/auth', cards }, { kind: 'pr', repo: 'acme/api', number: 7, cards }].map(unitStableKey)
    // Unstamped root Build: canonical-only, legacy-only and mixed rounds all resolve to the root card.
    for (const [root, retry] of [['build', 'build'], ['implement', 'implement'], ['build', 'implement'], ['implement', 'build']] as const) {
      const cards = [card({ id: 't_late', phase: retry, created_at: 9 }), card({ id: 't_root', phase: root, created_at: 1 }), card({ id: 't_v', phase: 'verify-code', created_at: 0 })]
      expect(lifecycle(cards)).toEqual(['card:t_root', 'card:t_root', 'card:t_root'])
    }
    // A stamped slug on any canonical delivery card wins across the lifecycle.
    for (const phase of ['build', 'verify-code', 'verify-behavior']) {
      expect(lifecycle([card({ id: 't_root', phase: 'build', created_at: 1 }), card({ id: 't_s', phase, unit: 'auth-unit', created_at: 2 })])).toEqual(['unit:auth-unit', 'unit:auth-unit', 'unit:auth-unit'])
    }
    // Non-delivery phases and case / whitespace variants are not Build aliases.
    for (const phase of ['define', 'design', 'Build', ' build', 'verify']) expect(unitStableKey({ cards: [card({ id: 't_x', phase, unit: 'slug', created_at: 1 })] })).toBeNull()
  })
  test('property: a canonical-phase unit keys identically to its legacy-phase twin', () => {
    const legacyOf: Record<string, string> = { build: 'implement', 'verify-code': 'verify-diff', 'verify-behavior': 'verify-blackbox' }
    const phase = fc.constantFrom('build', 'verify-code', 'verify-behavior', 'implement', 'verify-diff', 'verify-blackbox', 'define')
    const cardArb = fc.record({ phase, created_at: fc.integer({ min: 0, max: 9 }), unit: fc.option(fc.constantFrom('auth-unit', 'other'), { nil: null }) })
    fc.assert(fc.property(fc.array(cardArb, { maxLength: 5 }), fc.constantFrom('card', 'local', 'pr'), (raw, kind) => {
      const cards = raw.map((o, i) => card({ id: `t_${i}`, ...o }))
      const legacy = cards.map(c => ({ ...c, phase: legacyOf[String(c.phase)] ?? String(c.phase) }))
      const unit = { kind, branch: 'feat/x', repo: 'acme/api', number: 3 }
      return unitStableKey({ ...unit, cards }) === unitStableKey({ ...unit, cards: legacy })
    }), FC)
  })
})

describe('unitDisplayTitle', () => {
  const unit = { kind: 'pr', repo: 'acme/api', number: 4, cards: [card({ id: 't_b', phase: 'implement', created_at: 1 })] }
  test('looks the stable key up in unit_names', () => {
    expect(unitDisplayTitle(unit, { 'card:t_b': 'Refresh mutex and retry backoff' })).toBe('Refresh mutex and retry backoff')
    expect(unitDisplayTitle(unit, { 'pr:acme/api#4': 'Other' })).toBeNull()
    expect(unitDisplayTitle(unit, { 'card:t_b': 'x'.repeat(56) })).toBeNull()
    expect(unitDisplayTitle(unit, null)).toBeNull()
    expect(unitDisplayTitle({ kind: 'unlinked', cards: [] }, { 'null': 'x' })).toBeNull()
  })
  test('a canonical build root resolves the same cached name before PR, on a local branch and on its PR', () => {
    const cards = [card({ id: 't_qa_root', phase: 'build', created_at: 1 })]
    const names = { 'card:t_qa_root': 'OAuth Refresh Flow' }
    for (const u of [{ kind: 'card', cards }, { kind: 'local', branch: 'feat/oauth', cards }, { kind: 'pr', repo: 'acme/api', number: 4, cards }]) expect(unitDisplayTitle(u, names)).toBe('OAuth Refresh Flow')
  })
})

describe('cardDisplayTitle', () => {
  test('substantive cards show their display title; Verify cards never do', () => {
    expect(cardDisplayTitle(card({ phase: 'implement', display_title: 'Add session revocation' }))).toBe('Add session revocation')
    expect(cardDisplayTitle(card({ phase: 'define', display_title: ' Spec ' }))).toBe('Spec')
    for (const phase of ['verify-diff', 'verify-blackbox', 'verify-formal', 'verify-code', 'verify-behavior']) expect(cardDisplayTitle(card({ phase, display_title: 'Name' }))).toBeNull()
    expect(cardDisplayTitle(card({ phase: 'build', display_title: 'Add session revocation' }))).toBe('Add session revocation')
    expect(cardDisplayTitle(card({ phase: 'custom', title: '[Verify:diff] x', display_title: 'Name' }))).toBeNull()
    expect(cardDisplayTitle(card({ phase: 'custom', title: '[verify] x', display_title: 'Name' }))).toBeNull()
    expect(cardDisplayTitle(card({ phase: 'custom', title: 'Verify x', display_title: 'Name' }))).toBe('Name')
    expect(cardDisplayTitle(card({ phase: 'implement', display_title: `${H} name` }))).toBeNull()
    expect(cardDisplayTitle(card({ phase: 'implement' }))).toBeNull()
    expect(cardDisplayTitle(null)).toBeNull()
  })
})

describe('attentionSummaryOf', () => {
  test('both fields must be clean and within budget', () => {
    expect(attentionSummaryOf(att(' Blocked on token ', ' Add a guard. '))).toEqual({ headline: 'Blocked on token', detail: 'Add a guard.' })
    expect(attentionSummaryOf(att('h'.repeat(80), 'd'.repeat(320)))).toEqual({ headline: 'h'.repeat(80), detail: 'd'.repeat(320) })
    expect(attentionSummaryOf(att('h'.repeat(81)))).toBeNull()
    expect(attentionSummaryOf(att('h', 'd'.repeat(321)))).toBeNull()
    expect(attentionSummaryOf(att('h', ''))).toBeNull()
    expect(attentionSummaryOf(att('', 'd'))).toBeNull()
    expect(attentionSummaryOf(att('h', `${H} said no`))).toBeNull()
    expect(attentionSummaryOf(['h', 'd'])).toBeNull()
    expect(attentionSummaryOf(null)).toBeNull()
    expect(attentionSummaryOf('h')).toBeNull()
  })
})

describe('rawDiagnostics', () => {
  const raw = { title: '[implement] PR 3 Unit 2: fix', block_reason: 'raw block', last_error: ' ', summary: 'FAIL: x', watchdog_alert: { ...att('Stalled'), raw_reason: 'no side effects 18m' } }
  test('no summary: nothing moves', () => {
    expect(rawDiagnostics(card({ ...raw, watchdog_alert: null }))).toEqual({ failure: false, fields: [] })
    expect(rawDiagnostics(card({ title: 't', attention_summary: att('h'.repeat(81)) }))).toEqual({ failure: false, fields: [] })
  })
  test('a name only keeps the original title', () => {
    expect(rawDiagnostics(card({ ...raw, phase: 'implement', display_title: 'Fix', watchdog_alert: null }))).toEqual({ failure: false, fields: [['title', 'Original title', '[implement] PR 3 Unit 2: fix']] })
  })
  test('a summarized failure moves every non-blank raw failure field', () => {
    expect(rawDiagnostics(card(raw))).toEqual({ failure: true, fields: [
      ['title', 'Original title', '[implement] PR 3 Unit 2: fix'], ['block-reason', 'Raw block reason', 'raw block'],
      ['watchdog', 'Watchdog raw reason', 'no side effects 18m'], ['summary', 'Worker summary', 'FAIL: x'],
    ] })
    expect(rawDiagnostics(card({ attention_summary: att('Rejected'), last_error: 'boom', title: null }))).toEqual({ failure: true, fields: [['error', 'Raw error', 'boom']] })
  })
})

describe('summaryAt / unitGateSummary', () => {
  const gates = { 'acme/api#4': att('CI is red'), 'acme/api#5': att('h'.repeat(81)) }
  test('summaryAt reads one ready own entry', () => {
    expect(summaryAt({ vp_1: att('Split') }, 'vp_1')).toEqual({ headline: 'Split', detail: 'Fix it and re-run the build.' })
    expect(summaryAt({ vp_1: att('Split') }, 'vp_2')).toBeNull()
    expect(summaryAt({ vp_1: att('Split') }, null)).toBeNull()
    expect(summaryAt({ vp_1: att('Split') }, '')).toBeNull()
    expect(summaryAt(null, 'vp_1')).toBeNull()
  })
  test('unitGateSummary keys unmerged PR units by lower-cased repo and number', () => {
    expect(unitGateSummary(gates, { kind: 'pr', repo: 'Acme/API', number: 4 })?.headline).toBe('CI is red')
    expect(unitGateSummary(gates, { kind: 'pr', repo: 'acme/api', number: 4, merged: true })).toBeNull()
    expect(unitGateSummary(gates, { kind: 'local', repo: 'acme/api', number: 4 })).toBeNull()
    expect(unitGateSummary(gates, { kind: 'pr', repo: '', number: 4 })).toBeNull()
    expect(unitGateSummary(gates, { kind: 'pr', repo: 'acme/api', number: '4' })).toBeNull()
    expect(unitGateSummary(gates, { kind: 'pr', repo: 'acme/api', number: 5 })).toBeNull()
  })
})

describe('currentPanelSummary / panelAttentionSummary', () => {
  const s = att('Vendors disagree on the fix')
  const panel = (consensus: string, hasDisagreement = false) => ({ id: 'vp_1', consensus, hasDisagreement })
  test('a summary shows while the panel disagrees or rejects / is inconclusive', () => {
    for (const p of [panel('reject'), panel('inconclusive'), panel('pending', true), panel('pass', true)]) {
      expect(currentPanelSummary(p, s)).toBe(s)
      expect(panelAttentionSummary({ vp_1: s }, p)).toEqual(s)
    }
  })
  test('a passing (or pending, agreeing) panel never shows its retained summary', () => {
    for (const p of [panel('pass'), panel('pending'), { id: 'vp_1', consensus: 'pass' }]) {
      expect(currentPanelSummary(p, s)).toBeNull()
      expect(panelAttentionSummary({ vp_1: s }, p)).toBeNull()
    }
  })
  test('no summary or no panel is null', () => {
    expect(currentPanelSummary(panel('reject'), null)).toBeNull()
    expect(currentPanelSummary(panel('reject'), undefined)).toBeNull()
    expect(panelAttentionSummary({ vp_2: s }, panel('reject'))).toBeNull()
    expect(panelAttentionSummary({ vp_1: s }, null)).toBeNull()
    expect(panelAttentionSummary({ vp_1: s }, undefined)).toBeNull()
  })
})

describe('unitActivePanels / unitPanelAttentionSummaries', () => {
  const code = { id: 'vp_code', consensus: 'pass', hasDisagreement: false }
  const behavior = { id: 'vp_behavior', consensus: 'reject', hasDisagreement: false }
  const other = { id: 'vp_other', consensus: 'reject', hasDisagreement: false }
  const sums = { vp_code: att('Code split'), vp_behavior: att('Behavior rejected'), vp_other: att('Other unit') }
  const unit = { activePanelIds: ['vp_behavior', 'vp_code'] }
  test('every active panel in panels order; other units\' panels never leak in', () => {
    expect(unitActivePanels([code, other, behavior], unit)).toEqual([code, behavior])
    for (const u of [{ activePanelIds: [] }, { activePanelIds: null }, {}]) expect(unitActivePanels([code, behavior], u)).toEqual([])
  })
  test('only current (rejecting / disagreeing) panels with a ready summary contribute', () => {
    expect(unitPanelAttentionSummaries(sums, [code, other, behavior], unit)).toEqual([att('Behavior rejected')])
    expect(unitPanelAttentionSummaries(sums, [{ ...code, hasDisagreement: true }, behavior], unit)).toEqual([att('Code split'), att('Behavior rejected')])
    expect(unitPanelAttentionSummaries({ vp_code: att('Code split') }, [code, behavior], unit)).toEqual([])
    expect(unitPanelAttentionSummaries(null, [code, behavior], unit)).toEqual([])
  })
})

describe('enhanceCardCallouts', () => {
  const blocked = { tone: 'danger', kind: 'blocked', text: 'raw reason' }
  const error = { tone: 'danger', kind: 'error', text: 'raw error' }
  const summarized = { ...att('Missing expiry check', 'Add an expiry guard.'), kind: 'card_attention' }
  const pr = { repo: 'acme/api', number: 7, url: 'https://github.com/acme/api/pull/7' }
  const impl = (id: string, at: number) => card({ id, phase: 'implement', status: 'done', pr, created_at: at })
  const verdict = (o: Partial<Card>) => card({ id: 't_v', phase: 'verify-diff', status: 'done', pr, created_at: 2, parents: ['t_i'], attention_summary: summarized, ...o })
  test('without a summary the deterministic callouts pass through', () => {
    expect(enhanceCardCallouts(card(), [blocked, error], [])).toEqual([{ ...blocked, headline: null, detail: null }, { ...error, headline: null, detail: null }])
    expect(enhanceCardCallouts(card({ attention_summary: att('h'.repeat(81)) }), [blocked], [])).toEqual([{ ...blocked, headline: null, detail: null }])
    expect(enhanceCardCallouts(card(), [], [])).toEqual([])
  })
  test('a card summary replaces every callout with one plain-English callout', () => {
    const c = card({ attention_summary: summarized })
    expect(enhanceCardCallouts(c, [blocked, error], [c])).toEqual([{ tone: 'danger', kind: 'blocked', text: 'raw reason', headline: 'Missing expiry check', detail: 'Add an expiry guard.' }])
  })
  test('an unresolved inconclusive (no deterministic callout) gets an attention callout', () => {
    const v = verdict({ verdict: 'inconclusive' })
    expect(enhanceCardCallouts(v, [], [impl('t_i', 1), v])).toEqual([{ tone: 'warn', kind: 'attention', text: null, headline: 'Missing expiry check', detail: 'Add an expiry guard.' }])
  })
  test('a summarized verdict superseded by a newer Build or same-phase pass stays empty', () => {
    for (const verdictWord of ['reject', 'inconclusive']) {
      const v = verdict({ verdict: verdictWord })
      expect(enhanceCardCallouts(v, [], [impl('t_i', 1), v, impl('t_i2', 3)])).toEqual([])
      const pass = card({ id: 't_v2', phase: 'verify-diff', status: 'done', pr, verdict: 'pass', created_at: 3, parents: ['t_i'] })
      expect(enhanceCardCallouts(v, [], [impl('t_i', 1), v, pass])).toEqual([])
    }
    // A settled card with no verdict and no callout keeps its summary out too.
    expect(enhanceCardCallouts(card({ status: 'done', attention_summary: summarized }), [], [])).toEqual([])
  })
  test('a Watchdog summary is tagged watchdog', () => {
    const c = card({ status: 'running', attention_summary: { ...att('Worker stalled for 18m'), kind: 'watchdog_alert' } })
    expect(enhanceCardCallouts(c, [], [c])).toEqual([{ tone: 'danger', kind: 'watchdog', text: null, headline: 'Worker stalled for 18m', detail: 'Fix it and re-run the build.' }])
    expect(enhanceCardCallouts(c, [{ tone: 'warn', kind: 'needs input', text: 'q' }], [c])[0]).toMatchObject({ tone: 'warn', kind: 'watchdog', text: 'q' })
  })
})

describe('clipLine', () => {
  test('folds whitespace, drops tainted text and ellipsizes past the budget', () => {
    expect(clipLine('  a \n b\t c ', 80)).toBe('a b c')
    expect(clipLine('abcdef', 6)).toBe('abcdef')
    expect(clipLine('abcdefg', 6)).toBe('abcde…')
    expect(clipLine('abcd  efg', 6)).toBe('abcd…')
    for (const v of [null, 3, '', ' \n ', `${H}: nope`]) expect(clipLine(v, 6)).toBeNull()
  })
  test('property: never longer than the budget', () => {
    fc.assert(fc.property(fc.string({ maxLength: 120 }), s => {
      const out = clipLine(s, 80)
      return out === null || ([...out].length <= 80 && out === out.trim() && !/\n/.test(out))
    }), FC)
  })
})

describe('collapsedUnitAttentionSubtitle', () => {
  const blockedCard = card({ id: 't_b', status: 'blocked', block_reason: 'Need the staging token', phase: 'implement' })
  const unit = (state: string, cards: Card[], tone: string | undefined = 'bad') => ({ state, tone, cards })
  const sub = (o: Partial<Parameters<typeof collapsedUnitAttentionSubtitle>[0]>) => collapsedUnitAttentionSubtitle({ open: false, unit: unit('attention', [blockedCard]), wsCards: [blockedCard], panelSummaries: [], gateSummary: null, fallbacks: [], ...o })
  test('calm invariant: open, running, done, merged or queued units never get a subtitle', () => {
    expect(sub({ open: true })).toBeNull()
    for (const state of ['running', 'done', 'merged', 'queued', 'human', 'gate_wait']) expect(sub({ unit: unit(state, [blockedCard]) })).toBeNull()
  })
  test('a ready summary wins over the raw reason (Watchdog first)', () => {
    const w = card({ ...blockedCard, watchdog_alert: att('Worker stalled'), attention_summary: att('Blocked on token') })
    expect(sub({ unit: unit('attention', [w]), wsCards: [w] })).toEqual({ text: 'Worker stalled', tone: 'bad' })
    const a = card({ ...blockedCard, attention_summary: att('Blocked on token') })
    expect(sub({ unit: unit('attention', [a]), wsCards: [a], panelSummaries: [att('Panel split')] })).toEqual({ text: 'Blocked on token', tone: 'bad' })
    expect(sub({ panelSummaries: [att('Panel split'), att('Panel two')], gateSummary: att('CI red') })).toEqual({ text: 'Panel split', tone: 'bad' })
    expect(sub({ panelSummaries: [null, att('Behavior rejected')], gateSummary: att('CI red') })).toEqual({ text: 'Behavior rejected', tone: 'bad' })
    expect(sub({ gateSummary: att('CI red') })).toEqual({ text: 'CI red', tone: 'bad' })
  })
  test('else the raw block reason, error or caller fallback; needs_input reads warn', () => {
    expect(sub({})).toEqual({ text: 'Need the staging token', tone: 'bad' })
    const err = card({ id: 't_e', status: 'blocked', last_error: 'exit 1' })
    expect(sub({ unit: unit('needs_input', [err], 'warn'), wsCards: [err] })).toEqual({ text: 'exit 1', tone: 'warn' })
    const bare = card({ id: 't_r', status: 'blocked' })
    expect(sub({ unit: { state: 'attention', tone: undefined, cards: [bare] }, wsCards: [bare], fallbacks: [null, 'Lanes disagree'] })).toEqual({ text: 'Lanes disagree', tone: 'warn' })
    expect(sub({ unit: unit('attention', [bare]), wsCards: [bare] })).toBeNull()
  })
  test('only cards that need attention contribute', () => {
    const calm = card({ id: 't_ok', status: 'done', last_error: 'old error', attention_summary: att('Old') })
    expect(sub({ unit: unit('attention', [calm]), wsCards: [calm], fallbacks: ['Checks failed'] })).toEqual({ text: 'Checks failed', tone: 'bad' })
  })
  test('property: open units never get a subtitle', () => {
    fc.assert(fc.property(fc.constantFrom('attention', 'needs_input', 'running', 'done'), fc.string(), (state, reason) => sub({ open: true, unit: unit(state, [card({ status: 'blocked', block_reason: reason })]) }) === null), FC)
  })
  test('a live Merge Gate leads the deterministic fallbacks: CI failed names two checks, an unreachable forge names the forge', () => {
    const head = 'a'.repeat(40)
    const pr = card({ id: 't_p', phase: 'implement', status: 'done', pr: { repo: 'acme/api', number: 7, head_sha: head }, change: { forge: 'gitlab', change_id: 7 } })
    const snapshot = (o: Record<string, unknown>) => ({ repo: 'acme/api', forge: 'gitlab', change_id: 7, head_sha: head, ok: true, checked_at: '2027-01-01T00:00:00Z', ...o })
    const gateOf = (o: Record<string, unknown>) => resolveUnitMergeGate({ kind: 'pr', number: 7, repo: 'acme/api', url: null, merged: false, cards: [pr], checks: null, flow: { diff: 'done', bb: 'done' } }, [snapshot(o)])
    const failed = gateOf({ ci: { checks: [{ name: 'unit tests (py3.12)', status: 'fail' }, { name: 'desktop-mutation', status: 'fail' }, { name: 'lint', status: 'fail' }] } })
    expect(sub({ unit: unit('attention', [pr]), wsCards: [pr], gate: failed, fallbacks: ['Checks failed'] })).toEqual({ text: 'Merge Gate · CI failed: unit tests (py3.12), desktop-mutation', tone: 'bad' })
    expect(sub({ unit: unit('attention', [pr], 'warn'), wsCards: [pr], gate: gateOf({ ok: false }) })).toEqual({ text: "Merge Gate · Couldn't reach GitLab", tone: 'warn' })
    expect(sub({ unit: unit('attention', [pr]), wsCards: [pr], gate: failed, gateSummary: att('CI red') })).toEqual({ text: 'CI red', tone: 'bad' })
    expect(sub({ unit: unit('done', [pr]), wsCards: [pr], gate: failed })).toBeNull()
    expect(sub({ unit: unit('attention', [pr]), wsCards: [pr], gate: gateOf({}), fallbacks: ['Checks failed'] })).toEqual({ text: 'Checks failed', tone: 'bad' })
    const wsGate = { state: 'attention', kind: 'pr', repo: 'acme/api', number: 7, merged: false, activePanelIds: [], cards: [pr], mergeGate: failed }
    expect(collapsedWorkstreamAttentionSubtitle({ open: false, state: 'attention', wsCards: [pr], meta: null, units: [wsGate], panels: [] })).toEqual({ text: 'Merge Gate · CI failed: unit tests (py3.12), desktop-mutation', tone: 'bad' })
  })
})

describe('collapsedWorkstreamAttentionSubtitle', () => {
  const ask = card({ id: 't_q', status: 'blocked', block_kind: 'needs_input', block_reason: 'Design paused: choose fallback' })
  const hard = card({ id: 't_h', status: 'blocked', block_reason: 'Disk full' })
  const prUnit = (o: Record<string, unknown> = {}) => ({ state: 'attention', kind: 'pr', repo: 'A/B', number: 1, merged: false, activePanelIds: ['vp_a'], ...o })
  const rejected = { id: 'vp_a', consensus: 'reject', hasDisagreement: false }
  const split = { id: 'vp_b', consensus: 'pass', hasDisagreement: true }
  const ws = (o: Partial<Parameters<typeof collapsedWorkstreamAttentionSubtitle>[0]>) =>
    collapsedWorkstreamAttentionSubtitle({ open: false, state: 'attention', wsCards: [ask], meta: null, units: [], panels: [], ...o })
  test('calm invariant: open or non-attention workstreams never get a subtitle', () => {
    expect(ws({ open: true })).toBeNull()
    for (const state of ['active', 'completed']) expect(ws({ state })).toBeNull()
  })
  test('needs_input reads warn; a hard block reads bad', () => {
    expect(ws({})).toEqual({ text: 'Design paused: choose fallback', tone: 'warn' })
    expect(ws({ wsCards: [ask, hard] })).toEqual({ text: 'Design paused: choose fallback', tone: 'bad' })
  })
  test('ready card summaries, then current panel and gate summaries (unit order), then raw text', () => {
    const meta = { panel_summaries: { vp_b: att('Panel B'), vp_a: att('Panel A') }, gate_summaries: { 'a/b#1': att('Gate') } }
    const units = [prUnit({ activePanelIds: ['vp_b'] }), prUnit()]
    const panels = [rejected, split]
    expect(ws({ wsCards: [card({ ...ask, attention_summary: att('Waiting on you') })], meta, units, panels })).toEqual({ text: 'Waiting on you', tone: 'warn' })
    expect(ws({ meta, units, panels })).toEqual({ text: 'Panel B', tone: 'warn' })
    expect(ws({ meta: { gate_summaries: meta.gate_summaries }, units, panels })).toEqual({ text: 'Gate', tone: 'warn' })
    expect(ws({ meta: { panel_summaries: [att('x')] as never }, units, panels })).toEqual({ text: 'Design paused: choose fallback', tone: 'warn' })
  })
  test('a panel-hold attention with no attention card reads bad, and no text means no subtitle', () => {
    const done = card({ id: 't_d', status: 'done' })
    expect(ws({ wsCards: [done], meta: { panel_summaries: { vp_a: att('Panel rejected') } }, units: [prUnit()], panels: [rejected] })).toEqual({ text: 'Panel rejected', tone: 'bad' })
    expect(ws({ wsCards: [done] })).toBeNull()
  })
  test('a passed panel summary never masks a current needs-input reason', () => {
    const meta = { panel_summaries: { vp_a: att('Vendors disagree on the old fix') } }
    const passed = { id: 'vp_a', consensus: 'pass', hasDisagreement: false }
    expect(ws({ meta, units: [prUnit()], panels: [passed] })).toEqual({ text: 'Design paused: choose fallback', tone: 'warn' })
    // Neither does a cached summary of a panel no attention unit is governed by (superseded / calm unit / unknown).
    for (const units of [[prUnit({ activePanelIds: [] })], [prUnit({ state: 'done' })], []]) {
      expect(ws({ meta, units, panels: [rejected] })).toEqual({ text: 'Design paused: choose fallback', tone: 'warn' })
    }
    expect(ws({ meta, units: [prUnit({ state: 'needs_input' })], panels: [rejected] })).toEqual({ text: 'Vendors disagree on the old fix', tone: 'warn' })
  })
  test('every active governing panel contributes: a newer passing Code panel never masks a rejecting Behavior panel', () => {
    const code = { id: 'vp_code', consensus: 'pass', hasDisagreement: false }
    const behavior = { id: 'vp_behavior', consensus: 'reject', hasDisagreement: false }
    const meta = { panel_summaries: { vp_behavior: att('Behavior Check found duplicate charges') } }
    const units = [prUnit({ activePanelIds: ['vp_code', 'vp_behavior'] })]
    const done = card({ id: 't_d', status: 'done' })
    for (const panels of [[code, behavior], [behavior, code]]) {
      expect(ws({ wsCards: [done], meta, units, panels })).toEqual({ text: 'Behavior Check found duplicate charges', tone: 'bad' })
    }
  })
  test('a merged or calm unit gate summary never masks another unit\'s attention reason', () => {
    const meta = { gate_summaries: { 'a/b#1': att('Merge Gate held: CI is red') } }
    for (const u of [prUnit({ merged: true }), prUnit({ state: 'done' }), prUnit({ state: 'running' })]) {
      expect(ws({ meta, units: [u], panels: [] })).toEqual({ text: 'Design paused: choose fallback', tone: 'warn' })
    }
    expect(ws({ meta, units: [prUnit()], panels: [] })).toEqual({ text: 'Merge Gate held: CI is red', tone: 'warn' })
  })
  test('cards of a merged PR unit never lead or tone the Workstream subtitle', () => {
    expect(ws({ wsCards: [hard, ask], units: [prUnit({ merged: true, cards: [hard] })] })).toEqual({ text: 'Design paused: choose fallback', tone: 'warn' })
    expect(ws({ wsCards: [hard, ask], units: [prUnit({ merged: false, cards: [hard] })] })).toEqual({ text: 'Disk full', tone: 'bad' })
    expect(ws({ wsCards: [ask], units: [prUnit({ merged: true, cards: [ask] })] })).toBeNull()
  })
  describe('Summary Off: deterministic fallbacks of attention units', () => {
    const done = card({ id: 't_d', status: 'done' })
    const dissent = (o: Record<string, unknown> = {}) => ({ id: 'vp_a', consensus: 'pass', hasDisagreement: true, dissent: { lead: 'openai reject vs anthropic pass' }, ...o })
    const failing = { status: 'fail', lead: 'CI failed on the exact head' }
    test('a current panel dissent lead, then a failing Mechanical Verification lead', () => {
      expect(ws({ wsCards: [done], units: [prUnit()], panels: [dissent()] })).toEqual({ text: 'openai reject vs anthropic pass', tone: 'bad' })
      expect(ws({ wsCards: [done], units: [prUnit({ state: 'needs_input', activePanelIds: [], checks: failing })] })).toEqual({ text: 'CI failed on the exact head', tone: 'bad' })
      expect(ws({ wsCards: [done], units: [prUnit({ activePanelIds: [], checks: failing }), prUnit()], panels: [dissent()] })).toEqual({ text: 'openai reject vs anthropic pass', tone: 'bad' })
      expect(ws({ wsCards: [done], units: [prUnit()], panels: [dissent({ consensus: 'reject', hasDisagreement: false })] })).toEqual({ text: 'openai reject vs anthropic pass', tone: 'bad' })
    })
    test('a workstream held only by failing Mechanical Verification (no attention card) reads the checks lead as bad', () => {
      const blocked = prUnit({ activePanelIds: [], checks: failing })
      expect(ws({ wsCards: [done], units: [blocked] })).toEqual({ text: 'CI failed on the exact head', tone: 'bad' })
      // Merged / passing, collapsed-open or no longer attention: zero subtitles.
      for (const o of [{ open: true }, { state: 'completed' }, { units: [prUnit({ state: 'merged', merged: true, activePanelIds: [], checks: failing })] }, { units: [prUnit({ state: 'done', activePanelIds: [], checks: { status: 'pass', lead: 'ok' } })] }]) {
        expect(ws({ wsCards: [done], units: [blocked], ...o })).toBeNull()
      }
    })
    test('ready summaries and raw block reasons keep priority over the fallbacks', () => {
      const units = [prUnit({ checks: failing })]
      expect(ws({ units, panels: [dissent()] })).toEqual({ text: 'Design paused: choose fallback', tone: 'warn' })
      expect(ws({ wsCards: [done], meta: { panel_summaries: { vp_a: att('Vendors split') } }, units, panels: [dissent()] })).toEqual({ text: 'Vendors split', tone: 'bad' })
    })
    test('passed panels, passing / pending checks, calm or ungoverned units and tainted leads contribute nothing', () => {
      const none = (o: Partial<Parameters<typeof collapsedWorkstreamAttentionSubtitle>[0]>) => expect(ws({ wsCards: [done], ...o })).toBeNull()
      none({ units: [prUnit()], panels: [dissent({ hasDisagreement: false })] })
      for (const status of ['pass', 'pending', undefined]) none({ units: [prUnit({ activePanelIds: [], checks: { ...failing, status } })] })
      for (const state of ['running', 'done', 'gate_wait', 'merged']) none({ units: [prUnit({ state, checks: failing })], panels: [dissent()] })
      none({ units: [prUnit({ activePanelIds: [] })], panels: [dissent()] })
      none({ units: [prUnit({ checks: { status: 'fail', lead: `${H} probe failed` } })], panels: [dissent({ dissent: { lead: `${H} reject` } })] })
      none({ units: [prUnit({ checks: null })], panels: [dissent({ dissent: null })] })
      expect(ws({ open: true, wsCards: [done], units: [prUnit()], panels: [dissent()] })).toBeNull()
      expect(ws({ state: 'completed', wsCards: [done], units: [prUnit()], panels: [dissent()] })).toBeNull()
    })
  })
  describe('Summary Off: a rejected / inconclusive Verify card leads with its own text', () => {
    const line = 'Code Check rejected #171: missing glossary alias guard'
    const pr = { repo: 'A/B', number: 1, url: 'https://github.com/A/B/pull/1' }
    const verify = (o: Partial<Card> = {}) => card({ id: 't_v', phase: 'verify-diff', status: 'done', verdict: 'reject', summary: line, pr, parents: ['t_i'], created_at: 2, ...o })
    const build = card({ id: 't_i', phase: 'implement', status: 'done', pr, created_at: 1 })
    test('a done reject reads bad and an inconclusive reads warn; long summaries clip to one line', () => {
      expect(ws({ wsCards: [build, verify()] })).toEqual({ text: line, tone: 'bad' })
      expect(ws({ wsCards: [build, verify({ verdict: 'inconclusive' })] })).toEqual({ text: line, tone: 'warn' })
      const long = verify({ summary: `Rejected:\n${'x'.repeat(200)}` })
      expect(ws({ wsCards: [build, long] })).toEqual({ text: `Rejected: ${'x'.repeat(MAX_HEADLINE_CHARS - 11)}…`, tone: 'bad' })
      // The Unit subtitle shares the same fallback.
      expect(collapsedUnitAttentionSubtitle({ open: false, unit: { state: 'attention', tone: 'bad', cards: [build, verify()] }, wsCards: [build, verify()], panelSummaries: [], gateSummary: null, fallbacks: [] })).toEqual({ text: line, tone: 'bad' })
    })
    test('a headline-only attention_summary beats the worker summary; complete summaries, raw reasons and leads beat both', () => {
      expect(ws({ wsCards: [build, verify({ attention_summary: { headline: 'Alias guard missing' } as never })] })).toEqual({ text: 'Alias guard missing', tone: 'bad' })
      expect(ws({ wsCards: [build, verify({ attention_summary: att('Alias guard missing') })] })).toEqual({ text: 'Alias guard missing', tone: 'bad' })
      expect(ws({ wsCards: [build, verify({ last_error: 'exit 1' })] })).toEqual({ text: 'exit 1', tone: 'bad' })
      expect(ws({ wsCards: [ask, build, verify()] })).toEqual({ text: 'Design paused: choose fallback', tone: 'bad' })
      expect(ws({ wsCards: [build, verify()], meta: { panel_summaries: { vp_a: att('Panel rejected') } }, units: [prUnit()], panels: [rejected] })).toEqual({ text: 'Panel rejected', tone: 'bad' })
      expect(ws({ wsCards: [build, verify()], units: [prUnit({ activePanelIds: [], checks: { status: 'fail', lead: 'CI failed' } })] })).toEqual({ text: 'CI failed', tone: 'bad' })
    })
    test('superseded, merged, passing or barrier-tainted verdict text never renders', () => {
      const fix = card({ id: 't_f', phase: 'implement', status: 'running', pr, created_at: 3 })
      expect(ws({ wsCards: [build, verify(), fix] })).toBeNull()
      const v = verify()
      expect(ws({ wsCards: [build, v], units: [prUnit({ merged: true, cards: [build, v] })] })).toBeNull()
      for (const verdict of ['pass', null, 'unknown']) expect(ws({ wsCards: [build, verify({ verdict })] })).toBeNull()
      expect(ws({ wsCards: [build, verify({ summary: `${H} scenario 3 failed`, attention_summary: { headline: `${H} s3` } as never })] })).toBeNull()
      expect(ws({ wsCards: [build, verify({ summary: '   ' })] })).toBeNull()
      // Only verdict cards fall back to their worker summary: a bare block keeps no subtitle.
      expect(ws({ wsCards: [card({ id: 't_b', status: 'blocked', summary: line, attention_summary: { headline: line } as never })] })).toBeNull()
    })
  })
})

describe('trail workstream names', () => {
  const names = { 'acme-oauth': 'OAuth token refresh', tainted: `${H} plan`, constructor: 'x' }
  test('workstreamNamesOf merges the payloads, later pages winning', () => {
    expect(workstreamNamesOf({ workstream_names: { a: 'A', b: 'B' } }, null, { workstream_names: { b: 'B2' } }, { workstream_names: ['x'] }, { workstream_names: 'x' })).toEqual({ a: 'A', b: 'B2' })
    expect(workstreamNamesOf()).toEqual({})
    expect(workstreamNamesOf(undefined, {})).toEqual({})
  })
  test('trailWorkstreamLabel prefers a clean human name', () => {
    expect(trailWorkstreamLabel('acme-oauth', names, 'acme-oauth')).toBe('OAuth token refresh')
    expect(trailWorkstreamLabel('tainted', names, 'tainted')).toBe('tainted')
    expect(trailWorkstreamLabel('other', names, 'other-slug')).toBe('other-slug')
    expect(trailWorkstreamLabel(null, names, 'fb')).toBe('fb')
    expect(trailWorkstreamLabel('acme-oauth', null, 'fb')).toBe('fb')
  })
  const row = (o: Partial<TrailDecision> = {}): TrailDecision => ({ id: 'd_1', workstream: 'acme-oauth', decision: 'change_gate', why: 'ok', result: 'pass', ...o })
  test('matchesTrailQueryWithNames matches the human name and the raw slug', () => {
    expect(matchesTrailQueryWithNames(row(), 'token refresh', names)).toBe(true)
    expect(matchesTrailQueryWithNames(row(), ' TOKEN ', names)).toBe(true)
    expect(matchesTrailQueryWithNames(row({ workstream: 'zzz' }), 'here', names)).toBe(false)
    expect(matchesTrailQueryWithNames(row(), 'acme-oauth', names)).toBe(true)
    expect(matchesTrailQueryWithNames(row(), '', names)).toBe(true)
    expect(matchesTrailQueryWithNames(row(), 'nomatch', names)).toBe(false)
    expect(matchesTrailQueryWithNames(row({ workstream: 'zzz' }), 'token', names)).toBe(false)
    expect(matchesTrailQueryWithNames(row(), 'token', null)).toBe(false)
    expect(matchesTrailQueryWithNames(null, 'token', names)).toBe(false)
  })
  test('withheld rows and holdout needles never match by name', () => {
    expect(matchesTrailQueryWithNames(row({ why: `see ${H}` }), 'token', names)).toBe(false)
    expect(matchesTrailQueryWithNames(row({ result: `${H}` }), 'token', names)).toBe(false)
    expect(matchesTrailQueryWithNames(row({ decision: `${H}_x` }), 'token', names)).toBe(false)
    expect(matchesTrailQueryWithNames(row({ workstream: 'x' }), H, { x: `a ${H}` })).toBe(false)
    expect(matchesTrailQueryWithNames(row({ workstream: 'tainted' }), 'plan', names)).toBe(false)
  })
  test('withNameSearch keeps the base predicate and adds name matching', () => {
    const seen: TrailFilters[] = []
    const pred = (d: TrailDecision, f: TrailFilters) => { seen.push(f); return d.id !== 'd_x' }
    const p = withNameSearch(pred, names)
    expect(p(row(), { q: 'token', repo: 'r' })).toBe(true)
    expect(seen[0]).toEqual({ q: '', repo: 'r' })
    expect(p(row({ id: 'd_x' }), { q: 'token' })).toBe(false)
    expect(p(row(), { q: 'nomatch' })).toBe(false)
  })
})
