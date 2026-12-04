import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { EvidencePill, LocalVerification, TrailDecision, TrailFold } from '../types/domain'
import { attentionFlagTitle, decisionTitle, decisionTitleSpans, decisionTooltip, humanizeEvidencePill, inlineTextSpans, humanizeSnapshotSource, matchesTrailQuery, rewriteFixRound, routineFoldLabel, routineFoldText, splitVerificationBadges, trailEvidencePills, trailRowPredicate, trailScanEvidence } from './labels'
import { forgeLinks } from './forge'
import { evidencePills, humanDecision, scanEvidence } from './trail'

const OR = forgeLinks({ forge: 'github', repo: 'o/r', url: 'https://github.com/o/r' })

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 5501, numRuns: 150 } as const

const verification = (over: Partial<LocalVerification>): LocalVerification => ({ verified: true, mode: 'standard', label: 'Code Check PASS · Behavior Check PASS', reason: '', lanes: [], ...over })

describe('humanizeSnapshotSource', () => {
  test('snake_case and runs of whitespace read as single spaces', () => {
    expect(humanizeSnapshotSource('panel_consensus')).toBe('panel consensus')
    expect(humanizeSnapshotSource('merge')).toBe('merge')
    expect(humanizeSnapshotSource('  a__b  c ')).toBe('a b c')
    expect(humanizeSnapshotSource('_x_')).toBe('x')
  })
  test('non-strings and blanks fail closed to unknown', () => {
    expect(humanizeSnapshotSource(undefined)).toBe('unknown')
    expect(humanizeSnapshotSource(null)).toBe('unknown')
    expect(humanizeSnapshotSource(3)).toBe('unknown')
    expect(humanizeSnapshotSource('')).toBe('unknown')
    expect(humanizeSnapshotSource(' _ ')).toBe('unknown')
  })
  test('property: never underscores, never edge or double spaces, never empty', () => {
    fc.assert(fc.property(fc.string(), s => {
      const h = humanizeSnapshotSource(s)
      return h.length > 0 && !h.includes('_') && !h.includes('  ') && h === h.trim()
    }), FC)
  })
})

describe('splitVerificationBadges', () => {
  test('standard pass is two separate check pills', () => {
    expect(splitVerificationBadges(verification({}))).toEqual([{ key: 'code', text: 'Code Check' }, { key: 'behavior', text: 'Behavior Check' }])
  })
  test('panel pass adds the Verification Panel pill', () => {
    expect(splitVerificationBadges(verification({ mode: 'panel', label: 'Panel PASS · 2 vendors' })).map(b => b.text)).toEqual(['Code Check', 'Behavior Check', 'Verification Panel'])
    expect(splitVerificationBadges(verification({ mode: 'panel' }))[2]).toEqual({ key: 'panel', text: 'Verification Panel' })
  })
  test('anything not verified yields no pills', () => {
    expect(splitVerificationBadges(null)).toEqual([])
    expect(splitVerificationBadges(undefined)).toEqual([])
    expect(splitVerificationBadges(verification({ verified: false }))).toEqual([])
    expect(splitVerificationBadges(verification({ verified: false, mode: 'panel' }))).toEqual([])
  })
  test('each call returns fresh pill objects', () => {
    const a = splitVerificationBadges(verification({}))
    const first = a[0]
    if (first) first.text = 'mutated'
    expect(splitVerificationBadges(verification({}))[0]?.text).toBe('Code Check')
  })
})

const row = (id: string, over: Partial<TrailDecision> = {}): TrailDecision => ({ id, decision: 'land_change', why: '', ts: '2026-11-30T10:00:00Z', ...over } as TrailDecision)

describe('decisionTitle', () => {
  test('change_gate reads as the Merge Gate; every other code keeps its trail title', () => {
    expect(decisionTitle('change_gate')).toBe('Merge Gate check')
    expect(decisionTitle('pr_gate')).toBe('Merge Gate check') // historical read-only code
    expect(decisionTitle('pr_gate_wait')).toBe('Merge Gate wait')
    for (const code of ['land_change', 'bootstrap_verify', 'mechanical_verify', 'custom_code', 'toString', 'hasOwnProperty', '', null, undefined, 0]) {
      expect(decisionTitle(code)).toBe(humanDecision(code))
    }
    // Only the exact canonical code is retitled.
    expect(decisionTitle('PR_GATE')).toBe(humanDecision('PR_GATE'))
  })
  test('glossary codes, snake_case humanization, acronyms and IDs', () => {
    const cases: Array<[string, string]> = [
      ['panel_consensus', 'Panel consensus'], ['verify_diff', 'Code Check'], ['verify_blackbox', 'Behavior Check'], ['harness_drift', 'Harness drift'],
      ['verify_diff_verdict', 'Code Check verdict'], ['verify_blackbox_verdict', 'Behavior Check verdict'],
      ['ci_pre_gate', 'CI pre-gate'], ['ci_pre_gate_wait', 'CI pre-gate wait'], ['ui_api_sha_cli', 'UI API SHA CLI'], ['pr_review', 'PR review'], ['api', 'API'],
      ['escape_gap_analysis_t_9e7cc799', 'Escape gap analysis t_9e7cc799'], ['t_9e7cc799_retro', 't_9e7cc799 retro'],
      ['supersede_d_9fe3796cb0cb', 'Supersede d_9fe3796cb0cb'], ['rerun_change_gate_for_t_abcdef12', 'Rerun Merge Gate for t_abcdef12'], ['change_gate_wait', 'Merge Gate wait'],
      ['fix_round_2', 'Retry 2'], ['bump_fix_rounds', 'Bump retries'], ['  spaced__out  ', 'Spaced out'],
      ['cip_shape', 'Cip shape'], ['apis_ok', 'Apis ok'], ['x_t_12345', 'X t 12345'], ['t_xyz123', 'T xyz123'],
      ['land_change', 'Change landed'], ['mechanical_verify', 'Automated checks'], ['verify_panel_consensus', 'Panel consensus']
    ]
    for (const [code, title] of cases) expect([code, decisionTitle(code)]).toEqual([code, title])
  })
  test('paired backticks become code spans; unpaired ones are dropped, never shown raw', () => {
    expect(decisionTitleSpans('approve `foo_bar` now')).toEqual([{ code: false, text: 'Approve ' }, { code: true, text: 'foo_bar' }, { code: false, text: ' now' }])
    expect(decisionTitleSpans('`npm test` failed_twice')).toEqual([{ code: true, text: 'npm test' }, { code: false, text: ' failed twice' }])
    expect(decisionTitleSpans('unpaired ` tick')).toEqual([{ code: false, text: 'Unpaired tick' }])
    expect(decisionTitleSpans('``')).toEqual([])
    expect(decisionTitle('run `ci_pre_gate`')).toBe('Run ci_pre_gate')
  })
  test('holdout-mentioning codes are withheld; non-strings follow humanDecision', () => {
    for (const code of ['holdout_peek', 'see `HOLDOUT/x`', 'hold\u200bout']) expect(decisionTitleSpans(code)).toEqual([{ code: false, text: 'Details withheld' }])
    expect(decisionTitleSpans(null)).toEqual([])
    expect(decisionTitleSpans(7)).toEqual([{ code: false, text: '7' }])
    expect(decisionTitleSpans('   ')).toEqual([])
  })
  test('property: titles never show backticks, underscores outside IDs and code, or holdout text', () => {
    const word = fc.constantFrom('pr', 'ci', 'gate', 'fix', 'round', 'holdout', 't_9e7cc799', '`', 'x', 'panel', 'consensus', '')
    fc.assert(fc.property(fc.array(word, { maxLength: 8 }), fc.constantFrom('_', ' ', '__'), (words, sep) => {
      const code = words.join(sep)
      const spans = decisionTitleSpans(code)
      const title = decisionTitle(code)
      expect(title).toBe(spans.map(s => s.text).join(''))
      expect(title.includes('`')).toBe(false)
      expect(/holdout/i.test(title)).toBe(false)
      const plain = spans.filter(s => !s.code).map(s => s.text.replace(/(?<![A-Za-z0-9])[td]_[0-9a-f]{6,}(?![A-Za-z0-9])/g, '')).join('')
      expect(plain.includes('_')).toBe(false)
      expect(spans.every(s => s.text.length > 0)).toBe(true)
    }), FC)
  })
})

describe('decisionTooltip', () => {
  test('the canonical code without backticks; blank, non-string or holdout codes get no tooltip', () => {
    expect(decisionTooltip('merge `change_gate` now')).toBe('merge change_gate now')
    expect(decisionTooltip('unpaired ` tick')).toBe('unpaired tick')
    expect(decisionTooltip('spawn_fix_round')).toBe('spawn_fix_round')
    expect(decisionTooltip(' `ci_pre_gate` ')).toBe('ci_pre_gate')
    for (const v of [null, undefined, '', '   ', '``', ' ` ', 7, 'see `holdout/x`', 'hold\u200bout_peek']) expect(decisionTooltip(v)).toBeUndefined()
  })
})

describe('attentionFlagTitle', () => {
  test('lists each flagged result, withholding holdout-tainted ones and dashing blanks', () => {
    expect(attentionFlagTitle([row('d_a', { result: 'stalled' })])).toBe('1 active decision need attention: stalled')
    expect(attentionFlagTitle([row('d_a', { result: 'blocked' }), row('d_b', { result: 'holdout_peek' }), row('d_c', { result: ' ' })])).toBe('3 active decisions need attention: blocked, Details withheld, —')
    expect(attentionFlagTitle([])).toBe('0 active decisions need attention: ')
  })
})

describe('inlineTextSpans', () => {
  test('free text keeps code spans; blank, non-string and holdout text yields nothing', () => {
    expect(inlineTextSpans('run `make test` then `ship`')).toEqual([{ code: false, text: 'run ' }, { code: true, text: 'make test' }, { code: false, text: ' then ' }, { code: true, text: 'ship' }])
    expect(inlineTextSpans('a ` b')).toEqual([{ code: false, text: 'a  b' }])
    for (const v of ['', '  ', null, undefined, 3, 'the holdout scenario', '`HOLDOUT`']) expect(inlineTextSpans(v)).toEqual([])
  })
})

describe('routine fold captions', () => {
  const f = { kind: 'fold', key: 'fold:a', passed: 3, blocked: 0, other: 0, count: 3, decision: 'change_gate', from: '09:00', to: '10:05', rows: [] } as unknown as TrailFold
  test('routineFoldLabel strips only a trailing check suffix', () => {
    expect(routineFoldLabel('change_gate')).toBe('Merge Gate')
    expect(routineFoldLabel('bootstrap_verify')).toBe('Bootstrap verify')
    expect(routineFoldLabel('check_pr')).toBe('Check PR')
    expect(routineFoldLabel('a_check_b')).toBe('A check b')
    expect(routineFoldLabel('checks')).toBe('Checks')
    expect(routineFoldLabel(null)).toBe('')
  })
  test('routineFoldText humanizes the lead and keeps detail and span', () => {
    expect(routineFoldText(f)).toEqual({ lead: '3 routine Merge Gate checks', detail: '3 passed', span: '09:00–10:05' })
    expect(routineFoldText({ ...f, passed: 0, blocked: 1, other: 2 })).toEqual({ lead: '3 routine Merge Gate checks', detail: '0 passed, 1 blocked, 2 other', span: '09:00–10:05' })
    expect(routineFoldText({ ...f, count: 2, decision: 'bootstrap_verify', from: '10:05' })).toEqual({ lead: '2 routine Bootstrap verify checks', detail: '3 passed', span: '10:05' })
    expect(routineFoldText(f).lead).not.toContain('change_gate')
    expect(routineFoldText({ ...f, decision: 'pr_gate' }).lead).toBe('3 routine Merge Gate checks')
  })
})

describe('matchesTrailQuery', () => {
  const gate = row('d_1', { decision: 'change_gate', why: 'Flaky E2E', result: 'pass' })
  test('glossary title, canonical code and every canonical field match', () => {
    for (const q of ['Merge Gate check', ' merge gate ', 'GATE CHECK', 'change_gate', 'flaky', 'pass', 'd_1', '', '  ', null]) expect(matchesTrailQuery(gate, q)).toBe(true)
    for (const q of ['merge gate x', 'zzz']) expect(matchesTrailQuery(gate, q)).toBe(false)
    expect(matchesTrailQuery({ ...gate, decision: 'pr_gate' }, 'merge gate')).toBe(true)
    expect(matchesTrailQuery(row('m', { decision: 'land_change' }), 'merge gate')).toBe(false)
  })
  test('null rows match only empty queries; holdout needles and titles never match', () => {
    expect(matchesTrailQuery(null, '')).toBe(true)
    expect(matchesTrailQuery(null, 'merge gate')).toBe(false)
    expect(matchesTrailQuery(undefined, 'x')).toBe(false)
    expect(matchesTrailQuery(gate, 'holdout')).toBe(false)
    expect(matchesTrailQuery(row('h', { decision: 'holdout_peek' }), 'peek')).toBe(false)
    expect(matchesTrailQuery(row('h', { decision: 'holdout_peek' }), 'holdout peek')).toBe(false)
    // The withheld stand-in title is never a search oracle for holdout codes.
    expect(matchesTrailQuery(row('h', { decision: 'holdout_peek' }), 'withheld')).toBe(false)
    expect(matchesTrailQuery(row('h', { decision: 'escape_gap_analysis_t_9e7cc799' }), 'gap analysis t_9e7')).toBe(true)
  })
})

describe('trailRowPredicate', () => {
  const k = row('k', { decision: 'land_change', repo_slug: 'r1', phase: 'merge', result: 'merged' })
  const g = row('g', { decision: 'change_gate', actor: 'bot', repo_slug: 'r1', phase: 'gate', result: 'pass' })
  const s = row('s', { decision: 'land_change', phase: 'escape' })
  const pred = trailRowPredicate(new Set(['s']), null)
  const shown = (f: object) => [k, g, s].filter(d => pred(d, f)).map(d => d.id)
  test('free text also matches glossary titles; other filters still apply', () => {
    expect(shown({ preset: 'all', q: 'merge gate' })).toEqual(['g'])
    // `merge` hits the merge-phase land_change row and the change_gate title `Merge Gate check`.
    expect(shown({ preset: 'all', q: 'merge', showSup: true })).toEqual(['k', 'g'])
    expect(shown({ preset: 'all', q: 'change landed', showSup: true })).toEqual(['k', 's'])
    expect(shown({ preset: 'all', q: 'merged', showSup: true })).toEqual(['k'])
    expect(shown({ preset: 'all', q: 'merge' })).toEqual(['k', 'g'])
    expect(shown({ preset: 'all', q: 'merge gate', repo: 'r2' })).toEqual([])
    expect(shown({ preset: 'all', q: 'merge gate', phase: 'merge' })).toEqual([])
    expect(shown({ preset: 'all' })).toEqual(['k', 'g'])
    expect(shown({ preset: 'all', q: 'holdout' })).toEqual([])
  })
})

const LEGACY = /\bfix[\s_]+rounds?\b/i

describe('rewriteFixRound', () => {
  test('rewrites whole-word fix round(s), preserving the leading case', () => {
    expect(rewriteFixRound('fix round')).toBe('retry')
    expect(rewriteFixRound('Fix round')).toBe('Retry')
    expect(rewriteFixRound('fix rounds')).toBe('retries')
    expect(rewriteFixRound('Fix rounds')).toBe('Retries')
    expect(rewriteFixRound('Spawn fix round')).toBe('Spawn retry')
    expect(rewriteFixRound('Max fix rounds reached')).toBe('Max retries reached')
    expect(rewriteFixRound('fix round 2 and fix rounds 3')).toBe('retry 2 and retries 3')
  })
  test('leaves non-word-boundary and other-case text untouched', () => {
    for (const t of ['prefix round', 'fix rounding', 'round fix', 'FIX ROUND', 'fIx round', 'fix_round', 'fixround', 'affix rounds', 'fix roundsx', '', 'PR GATE']) expect(rewriteFixRound(t)).toBe(t)
  })
  test('property: text without the phrase is unchanged; rewritten text never says fix round', () => {
    fc.assert(fc.property(fc.string(), s => {
      const r = rewriteFixRound(s)
      return /\b[Ff]ix round/.test(s) || r === s
    }), FC)
    fc.assert(fc.property(fc.array(fc.constantFrom('fix round', 'Fix rounds', 'fix rounds', 'Fix round', ' ', 'x', '2'), { maxLength: 8 }), parts => {
      return !/\b[Ff]ix rounds?\b/.test(rewriteFixRound(parts.join(' ')))
    }), FC)
  })
})

describe('decisionTitle Retry terminology', () => {
  test('fix_round codes read as Retry / Retries', () => {
    expect(decisionTitle('spawn_fix_round')).toBe('Spawn retry')
    expect(decisionTitle('fix_round')).toBe('Retry')
    expect(decisionTitle('fix_rounds')).toBe('Retries')
    expect(decisionTitle('fix_round_check')).toBe('Retry check')
    expect(decisionTitle('max_fix_rounds_reached')).toBe('Max retries reached')
  })
  test('word boundaries and exact-case codes are preserved', () => {
    expect(decisionTitle('prefix_round')).toBe('Prefix round')
    expect(decisionTitle('fix_rounding')).toBe('Fix rounding')
    expect(decisionTitle('round_fix')).toBe('Round fix')
    expect(decisionTitle('PR_GATE')).toBe('PR GATE')
    expect(decisionTitle('toString')).toBe('ToString')
  })
  test('property: any *_fix_round(s)_* code title never reads fix round', () => {
    const word = fc.stringMatching(/^[a-z]{1,6}$/)
    fc.assert(fc.property(fc.array(word, { maxLength: 2 }), fc.constantFrom('fix_round', 'fix_rounds'), fc.array(word, { maxLength: 2 }), (pre, mid, post) => {
      const t = decisionTitle([...pre, mid, ...post].join('_'))
      return !LEGACY.test(t) && /retr(y|ies)/i.test(t)
    }), FC)
  })
  test('fold captions use Retry terms and keep the other routine captions', () => {
    const f = { kind: 'fold', key: 'fold:r', passed: 2, blocked: 0, other: 0, count: 2, decision: 'fix_round', from: '10:00', to: '10:05', rows: [] } as unknown as TrailFold
    expect(routineFoldLabel('fix_round_check')).toBe('Retry')
    expect(routineFoldText(f).lead).toBe('2 routine Retry checks')
    expect(routineFoldText({ ...f, decision: 'spawn_fix_round' }).lead).toBe('2 routine Spawn retry checks')
    expect(routineFoldText({ ...f, decision: 'change_gate' }).lead).toBe('2 routine Merge Gate checks')
    expect(routineFoldText({ ...f, decision: 'bootstrap_verify' }).lead).toBe('2 routine Bootstrap verify checks')
  })
})

describe('Retry evidence pills', () => {
  const spawn = row('d_1', { decision: 'spawn_fix_round', evidence: { pr_number: 65, fix_round: 2 } })
  const evOnly = row('d_2', { decision: 'change_gate', evidence: { pr_number: 65, fix_round: 2, max_fix_rounds: 3, prefix_round: 4, note: 'x' } })
  test('humanizeEvidencePill rewrites only the label and returns a copy', () => {
    const p: EvidencePill = { key: 'fix_round', label: 'fix round', text: '2', title: 'fix_round 2', tone: 'warn', href: 'h' }
    const h = humanizeEvidencePill(p)
    expect(h).toEqual({ key: 'fix_round', label: 'retry', text: '2', title: 'fix_round 2', tone: 'warn', href: 'h' })
    expect(h).not.toBe(p)
    expect(p.label).toBe('fix round')
    const bare: EvidencePill = { key: 'k', text: 't', title: 'fix round' }
    expect(humanizeEvidencePill(bare)).toEqual(bare)
    expect(humanizeEvidencePill(bare)).not.toBe(bare)
    expect('label' in humanizeEvidencePill(bare)).toBe(false)
  })
  test('trailEvidencePills relabels fix_round pills and keeps every other field', () => {
    const snap = JSON.stringify(evOnly.evidence)
    const raw = evidencePills(evOnly, OR)
    const got = trailEvidencePills(evOnly, OR)
    expect(got.map(p => p.key)).toEqual(raw.map(p => p.key))
    expect(got.find(p => p.key === 'fix_round')).toMatchObject({ label: 'retry', text: '2', title: 'fix_round 2' })
    expect(got.find(p => p.key === 'max_fix_rounds')).toMatchObject({ label: 'max retries', text: '3' })
    expect(got.find(p => p.key === 'prefix_round')?.label).toBe('prefix round')
    got.forEach((p, i) => {
      const { label: _a, ...rest } = p
      const { label: _b, ...rawRest } = raw[i]!
      expect(rest).toEqual(rawRest)
    })
    expect(JSON.stringify(evOnly.evidence)).toBe(snap)
    expect(trailEvidencePills(null, null)).toEqual(evidencePills(null, null))
  })
  test('trailScanEvidence relabels the top pills and keeps more', () => {
    for (const max of [1, 2, 3, 5]) {
      const raw = scanEvidence(evOnly, OR, max)
      const got = trailScanEvidence(evOnly, OR, max)
      expect(got.more).toBe(raw.more)
      expect(got.top.map(p => p.key)).toEqual(raw.top.map(p => p.key))
      expect(got.top.map(p => p.label ?? '').join('|')).not.toMatch(LEGACY)
    }
    expect(trailScanEvidence(spawn, null).top.find(p => p.key === 'fix_round')?.label).toBe('retry')
    expect(trailScanEvidence(spawn, null)).toEqual({ top: scanEvidence(spawn, null).top.map(humanizeEvidencePill), more: scanEvidence(spawn, null).more })
    expect(trailScanEvidence(evOnly, null, 1).top).toHaveLength(1)
  })
  test('property: arbitrary *_fix_round(s)* scalar keys never render a fix round label', () => {
    fc.assert(fc.property(fc.constantFrom('fix_round', 'fix_rounds', 'max_fix_rounds', 'fix_round_limit', 'last_fix_round'), fc.integer({ min: 0, max: 99 }), (k, v) => {
      const d = row('p', { decision: 'spawn_fix_round', evidence: { [k]: v } })
      const pill = trailEvidencePills(d, null).find(p => p.key === k)
      return !!pill && !LEGACY.test(`${pill.label} ${pill.text}`) && pill.text === String(v)
    }), FC)
  })
})

describe('matchesTrailQuery Retry and legacy queries', () => {
  const spawn = row('d_1', { decision: 'spawn_fix_round', why: 'Token-only arc stroke.', evidence: { pr_number: 65, fix_round: 2 } })
  const evOnly = row('d_2', { decision: 'change_gate', why: 'All clear.', evidence: { pr_number: 65, fix_round: 2, max_fix_rounds: 3 } })
  const plain = row('d_3', { decision: 'land_change', why: 'Merged.', evidence: { change_id: 7, prefix_round: 2 } })
  test('title-bearing rows match Retry and legacy queries', () => {
    for (const q of ['retry', 'spawn retry', 'Spawn Retry', 'retry 2', 'fix round', 'fix round 2', 'spawn_fix_round', 'fix_round']) expect(matchesTrailQuery(spawn, q)).toBe(true)
  })
  test('evidence-only rows match Retry and legacy pill phrases', () => {
    for (const q of ['retry', 'retry 2', 'max retries', 'max retries 3', 'retries 3', 'fix round 2', 'max fix rounds 3', 'fix_round']) expect(matchesTrailQuery(evOnly, q)).toBe(true)
    for (const q of ['retry 3', 'max retries 2', 'spawn retry']) expect(matchesTrailQuery(evOnly, q)).toBe(false)
  })
  test('unrelated rows never match Retry queries', () => {
    for (const q of ['retry', 'retry 2', 'max retries', 'spawn retry', 'stryker was here']) expect(matchesTrailQuery(plain, q)).toBe(false)
  })
  test('holdout stays fail-closed', () => {
    expect(matchesTrailQuery(spawn, 'holdout')).toBe(false)
    expect(matchesTrailQuery(spawn, 'retry holdout')).toBe(false)
    const leaky = row('d_4', { decision: 'land_change', evidence: { fix_round: 'holdout/x' } })
    expect(matchesTrailQuery(leaky, 'retry')).toBe(false)
    expect(matchesTrailQuery(leaky, 'retry holdout')).toBe(false)
  })
  test('trailRowPredicate finds fix_round rows by either wording', () => {
    const pred = trailRowPredicate(new Set(), null)
    const shown = (q: string) => [spawn, evOnly, plain].filter(d => pred(d, { preset: 'all', q } as never)).map(d => d.id)
    expect(shown('retry 2')).toEqual(['d_1', 'd_2'])
    expect(shown('fix round 2')).toEqual(['d_1', 'd_2'])
    expect(shown('max retries')).toEqual(['d_2'])
    expect(shown('spawn retry')).toEqual(['d_1'])
  })
})

describe('post-transform barrier: split-backtick references', () => {
  const SPLIT = ['See `hold`out/scenarios.json', 'check `hold`out', 'hold`out', '`hold`out', 'x `hold``out` y', 'hold`\u200b`out_peek']
  const text = (spans: readonly { text: string }[]) => spans.map(s => s.text).join('')
  test('titles, tooltips and inline text fail closed when backtick removal joins a restricted word', () => {
    for (const v of SPLIT) {
      expect(decisionTitleSpans(v)).toEqual([{ code: false, text: 'Details withheld' }])
      expect(decisionTitle(v)).toBe('Details withheld')
      expect(decisionTooltip(v)).toBeUndefined()
      expect(inlineTextSpans(v)).toEqual([])
    }
  })
  test('split backticks that do not join a restricted word still render', () => {
    expect(decisionTitleSpans('See `hold` out')).toEqual([{ code: false, text: 'See ' }, { code: true, text: 'hold' }, { code: false, text: ' out' }])
    expect(decisionTooltip('See `hold` out')).toBe('See hold out')
    expect(inlineTextSpans('hold `x` out')).toEqual([{ code: false, text: 'hold ' }, { code: true, text: 'x' }, { code: false, text: ' out' }])
  })
  test('a row whose decision, why or result renders a restricted word matches no non-blank query', () => {
    for (const field of ['decision', 'why', 'result'] as const) {
      const d = row('d_s', { decision: 'land_change', [field]: 'See `hold`out/scenarios.json' })
      for (const q of ['holdout', 'scenarios.json', 'withheld', 'see', 'd_s', 'merge']) expect(matchesTrailQuery(d, q)).toBe(false)
      for (const q of ['', '  ', null, undefined]) expect(matchesTrailQuery(d, q)).toBe(true)
      expect(trailRowPredicate(new Set(), null)(d, { preset: 'all', q: 'scenarios.json', showSup: true })).toBe(false)
    }
    expect(matchesTrailQuery(row('d_o', { decision: 'land_change', why: 'See `hold` out' }), 'hold')).toBe(true)
  })
  test('property: no rendered title, tooltip, inline text or search hit reveals a split restricted word', () => {
    const word = 'HoldOut'
    const split = fc.tuple(fc.integer({ min: 1, max: word.length - 1 }), fc.constantFrom('`', '``', '`\u200b`', '`x`'), fc.constantFrom('', 'See ', 'a `b` '), fc.constantFrom('', '/scenarios.json', '_peek', ' `c`'))
      .map(([i, sep, pre, post]) => `${pre}${word.slice(0, i)}${sep}${word.slice(i)}${post}`)
      .filter(v => /holdout/i.test(v.replace(/[`\p{Cf}]/gu, '')))
    fc.assert(fc.property(split, v => {
      const leaks = (s: string) => /holdout/i.test(s.normalize('NFKC').replace(/\p{Cf}/gu, ''))
      expect(leaks(text(decisionTitleSpans(v)))).toBe(false)
      expect(leaks(decisionTooltip(v) ?? '')).toBe(false)
      expect(leaks(text(inlineTextSpans(v)))).toBe(false)
      expect(matchesTrailQuery(row('d_p', { decision: v }), 'out')).toBe(false)
    }), FC)
  })
})
