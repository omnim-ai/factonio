import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { Card, LocalTarget, PublishPanel, TrailDecision, TrailFilters } from '../types/domain'
import { formatReplyPrompt } from './barrier'
import { resolveUnitMechanicalVerification } from './checks'
import { PHASE_LABEL, WIRE_PHASE_ALIASES } from './constants'
import { logDecisionDraft } from './decisions'
import { normalizeWirePhase, phaseDisplayLabel } from './formatters'
import { computeWorkstreamPanels, mixedPhases } from './panels'
import { localVerification, publishEligibility } from './publish'
import { cardsOfStage, laneMarks, stageOfPhase } from './sidebar'
import type { LaneMark } from './sidebar'
import { decisionDraftFor, designApprovalState, trailFilterPredicate } from './trail'
import { cardTitle, computeUnitFlow, computeUnitRounds, deliveryUnitKey, filterCards, isSupersededVerdict, isUnresolvedReject, partitionWorkstreamUnits, sortCards, spotlightCardTitle } from './workstreams'

// Canonical GLOSSARY.md wire phases (`build`, `verify-code`, `verify-behavior`) and their legacy twins
// (`implement`, `verify-diff`, `verify-blackbox`) must read identically everywhere (zero shadowing).

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1201, numRuns: 100 } as const

const CANON: Readonly<Record<string, string>> = { implement: 'build', 'verify-diff': 'verify-code', 'verify-blackbox': 'verify-behavior' }
const C = (o: Partial<Card> & { id: string }): Card => o as Card
const canonical = (c: Card): Card => (typeof c.phase === 'string' && Object.hasOwn(CANON, c.phase) ? { ...c, phase: CANON[c.phase]! } : c)
// JSON with every `phase` folded to its legacy key, so outputs embedding cards compare across eras.
const folded = (v: unknown) => JSON.stringify(v, (k, x: unknown) => (k === 'phase' ? normalizeWirePhase(x) : x))
const mixes = (cards: readonly Card[]) => fc.array(fc.boolean(), { minLength: cards.length, maxLength: cards.length })
  .map(flags => cards.map((c, i) => (flags[i] ? canonical(c) : c)))

describe('normalizeWirePhase', () => {
  test('canonical names fold onto legacy keys; legacy and other phases pass through', () => {
    expect(normalizeWirePhase('build')).toBe('implement')
    expect(normalizeWirePhase('verify-code')).toBe('verify-diff')
    expect(normalizeWirePhase('verify-behavior')).toBe('verify-blackbox')
    for (const p of ['implement', 'verify-diff', 'verify-blackbox', 'define', 'design', 'verify', 'gate', 'Build', ' build', '']) expect(normalizeWirePhase(p)).toBe(p)
  })
  test('non-strings and prototype keys never resolve to an alias', () => {
    for (const v of [null, undefined, 7, true, {}, ['build']]) expect(normalizeWirePhase(v)).toBe('')
    for (const k of ['constructor', 'toString', '__proto__', 'hasOwnProperty']) expect(normalizeWirePhase(k)).toBe(k)
  })
  test('property: idempotent, and only the three aliases change a string', () => {
    fc.assert(fc.property(fc.oneof(fc.string(), fc.constantFrom(...Object.keys(WIRE_PHASE_ALIASES))), s => {
      const n = normalizeWirePhase(s)
      expect(normalizeWirePhase(n)).toBe(n)
      expect(n === s).toBe(!Object.hasOwn(WIRE_PHASE_ALIASES, s))
    }), FC)
  })
  test('labels, sidebar stages and reply prompts read canonical phases like legacy ones', () => {
    for (const [legacy, canon] of Object.entries(CANON)) {
      expect(phaseDisplayLabel(canon)).toBe(phaseDisplayLabel(legacy))
      expect(stageOfPhase(canon)).toBe(stageOfPhase(legacy))
      expect(PHASE_LABEL[canon]).toBe(PHASE_LABEL[legacy]!)
      expect(formatReplyPrompt({ id: 't_1', phase: canon, title: 'x' })).toBe(formatReplyPrompt({ id: 't_1', phase: legacy, title: 'x' }))
    }
    expect([phaseDisplayLabel('build'), phaseDisplayLabel('verify-code'), phaseDisplayLabel('verify-behavior')]).toEqual(['build', 'code check', 'behavior check'])
    expect([stageOfPhase('build'), stageOfPhase('verify-code'), stageOfPhase('verify-behavior')]).toEqual(['build', 'code', 'behavior'])
    expect(formatReplyPrompt({ id: 't_1', phase: 'verify-code' })).toBe('Re: Factonio code check card t_1\n\nMy answer: ')
  })
})

describe('Decision Trail: mixed-era rows', () => {
  const F = (o: Partial<TrailFilters> = {}): TrailFilters => ({ repo: '', tenant: '', phase: '', showSup: true, preset: 'all', q: '', ...o })
  const rows = ['implement', 'build', 'verify-diff', 'verify-code', 'verify-blackbox', 'verify-behavior', 'verify', 'define', 'design']
    .map((phase, i) => ({ id: `d${i}`, phase, decision: 'spawn', ts: '2026-11-01T00:00:00Z' }) as TrailDecision)
  const pass = trailFilterPredicate(new Set(), null)
  const shown = (phase: string) => rows.filter(d => pass(d, F({ phase }))).map(d => d.phase)
  test('a phase filter matches both eras, from either spelling', () => {
    expect(shown('implement')).toEqual(['implement', 'build'])
    expect(shown('build')).toEqual(['implement', 'build'])
    expect(shown('verify-diff')).toEqual(['verify-diff', 'verify-code'])
    expect(shown('verify-behavior')).toEqual(['verify-blackbox', 'verify-behavior'])
    expect(shown('verify')).toEqual(['verify'])
    expect(shown('design')).toEqual(['design'])
    expect(shown('')).toEqual(rows.map(d => d.phase))
  })
  test('correction drafts keep a canonical target phase as its human-loggable legacy option', () => {
    const target = { id: 'x', phase: 'build', decision: 'spawn_implement' } as TrailDecision
    expect(decisionDraftFor(target, 't').phase).toBe('implement')
    expect(logDecisionDraft(target, 't').phase).toBe('implement')
    expect(decisionDraftFor({ ...target, phase: 'verify-code' }, 't').phase).toBe('gate')
    expect(logDecisionDraft({ ...target, phase: 'verify-code' }, 't').phase).toBe('')
    expect(logDecisionDraft({ ...target, phase: 7 } as unknown as TrailDecision, 't').phase).toBe('')
  })
  test('a newer canonical Build card settles design approval like a legacy one', () => {
    const design = C({ id: 'g', phase: 'design', status: 'done', created_at: 10 })
    for (const phase of ['implement', 'build']) expect(designApprovalState(design, [design, C({ id: 'b', phase, created_at: 11 })], [])).toBeNull()
    expect(designApprovalState(design, [design, C({ id: 'b', phase: 'verify-code', created_at: 11 })], [])).toBe('awaiting')
  })
})

describe('panel lanes: canonical spawn_verify keys', () => {
  const lane = (id: string, vendor: string) => C({ id, panel_id: 'p', panel_vendor: vendor, verdict: 'pass', status: 'done', created_at: 1 })
  const spawn = (lanes: Record<string, string>[]) => ({ id: 's', decision: 'spawn_verify', evidence: { panel_id: 'p', panel_lanes: lanes } }) as unknown as TrailDecision
  test('canonical-only, legacy-only and dual-key rows expect the same lanes', () => {
    const cards = [lane('c1', 'A'), lane('b1', 'A')]
    const missing = (lanes: Record<string, string>[]) => computeWorkstreamPanels(cards, [spawn(lanes)])[0]?.missingLaneIds
    expect(missing([{ verify_code_task_id: 'c1', verify_behavior_task_id: 'b2' }])).toEqual(['b2'])
    expect(missing([{ verify_diff_task_id: 'c1', verify_blackbox_task_id: 'b2' }])).toEqual(['b2'])
    expect(missing([{ verify_code_task_id: 'c2', verify_diff_task_id: 'c2', verify_behavior_task_id: 'b1', verify_blackbox_task_id: 'b1' }])).toEqual(['c2'])
  })
})

describe('Build / Code Check / Behavior Check cards: mixed-era parity', () => {
  const PR = { repo: 'acme/api', number: 7, url: 'https://github.com/acme/api/pull/7' }
  const SHA = 'a'.repeat(40)
  const TARGET: LocalTarget = { branch: 'feat/x', base_branch: 'main', head_sha: SHA, repo: 'acme/api' }
  const unit = [
    C({ id: 'i1', phase: 'implement', status: 'done', created_at: 2, pr: PR, title: '[build] Add thing', tenant: 'ws' }),
    C({ id: 'vd', phase: 'verify-diff', status: 'done', verdict: 'reject', created_at: 3, parents: ['i1'], pr: PR, tenant: 'ws' }),
    C({ id: 'vb', phase: 'verify-blackbox', status: 'done', verdict: 'pass', created_at: 4, parents: ['i1'], pr: PR, tenant: 'ws' }),
    C({ id: 'i2', phase: 'implement', status: 'done', created_at: 5, pr: PR, parents: ['vd'], tenant: 'ws' }),
    C({ id: 'vd2', phase: 'verify-diff', status: 'running', created_at: 6, parents: ['i2'], pr: PR, tenant: 'ws' })
  ]
  const ws = [C({ id: 'def', phase: 'define', status: 'done', created_at: 1, tenant: 'ws' }), ...unit]
  const local = [
    C({ id: 'li', phase: 'implement', status: 'done', created_at: 1, local_target: TARGET }),
    C({ id: 'ld', phase: 'verify-diff', status: 'done', verdict: 'pass', created_at: 2, local_target: TARGET }),
    C({ id: 'lb', phase: 'verify-blackbox', status: 'done', verdict: 'pass', created_at: 3, local_target: TARGET })
  ]
  const panels: PublishPanel[] = []
  // A passing receipt recorded after the first Build (created_at 2s) but before the Retry (5s).
  const GATE = { target_mode: 'pr', pr_number: 7, status: 'pass', harness_present: true, mechanical_checks: 'pass', gate_loosening: false, ts: '1970-01-01T00:00:03Z' }
  const byTenant = new Map([['ws', ws]])
  const snapshot = (cards: Card[], lcards: Card[]) => folded({
    rounds: computeUnitRounds(cards.slice(1)),
    flow: computeUnitFlow({ kind: 'pr', publishReady: false, cards: cards.slice(1) }, panels, false, 3),
    units: partitionWorkstreamUnits(cards, null, {}, [], panels),
    filtered: ['all', 'implement', 'verify', 'verify-diff'].map(f => filterCards(cards, new Map([['ws', cards]]), 'all', f).map(c => c.id)),
    sorted: sortCards(cards, cards).map(c => c.id),
    titles: cards.map(c => [cardTitle({ ...c, title: '' }), spotlightCardTitle({ ...c, title: PR.repo + '#7' }, null, cards)]),
    verification: localVerification(TARGET, lcards, panels),
    eligibility: lcards.map(c => publishEligibility(c, lcards, panels)),
    checks: [cards, cards.slice(0, 3)].map(cs => resolveUnitMechanicalVerification({ kind: 'pr', number: 7, cards: cs }, [GATE]))
  })
  test('fixtures exercise every legacy phase', () => {
    expect(new Set([...ws, ...local].map(c => c.phase))).toEqual(new Set(['define', 'implement', 'verify-diff', 'verify-blackbox']))
    expect(byTenant.get('ws')).toHaveLength(6)
    expect(publishEligibility(local[0], local, panels).eligible).toBe(true)
    expect(publishEligibility(canonical(local[1]!), local, panels)).toEqual({ eligible: false, reason: 'verify-card' })
    expect(resolveUnitMechanicalVerification({ kind: 'pr', number: 7, cards: ws }, [GATE])).toBeNull()
    expect(resolveUnitMechanicalVerification({ kind: 'pr', number: 7, cards: ws.slice(0, 4) }, [GATE])?.status).toBe('pass')
  })
  test('property: any canonical / legacy mix projects identically', () => {
    const base = snapshot(ws, local)
    fc.assert(fc.property(mixes(ws), mixes(local), (cards, lcards) => {
      expect(snapshot(cards, lcards)).toBe(base)
    }), FC)
  })
  test('an all-canonical board projects identically', () => {
    expect(snapshot(ws.map(canonical), local.map(canonical))).toBe(snapshot(ws, local))
  })
})

describe('Sidebar stage drawers: canonical cards read like legacy ones (unfolded)', () => {
  const round = [
    C({ id: 'b', phase: 'implement', status: 'blocked', created_at: 1, active_duration_seconds: 60 }),
    C({ id: 'c1', phase: 'verify-diff', status: 'done', verdict: 'pass', panel_id: 'p', panel_vendor: 'A', created_at: 2 }),
    C({ id: 'c2', phase: 'verify-diff', status: 'done', verdict: 'reject', panel_id: 'p', panel_vendor: 'B', created_at: 2 }),
    C({ id: 'h1', phase: 'verify-blackbox', status: 'running', panel_id: 'p', panel_vendor: 'A', created_at: 3 }),
    C({ id: 'd', phase: 'define', status: 'done', created_at: 0 })
  ]
  const spawn = { id: 's', decision: 'spawn_verify', evidence: { panel_id: 'p', vendors: ['A', 'B'] } } as unknown as TrailDecision
  const ids = (cs: readonly Card[]) => cs.map(c => c.id)
  test('cardsOfStage selects each stage across eras and ignores other / malformed phases', () => {
    const want = { build: ['b'], code: ['c1', 'c2'], behavior: ['h1'], checks: [], gate: [] } as const
    for (const cards of [round, round.map(canonical)]) {
      for (const [stage, expected] of Object.entries(want)) expect(ids(cardsOfStage(cards, stage as keyof typeof want))).toEqual([...expected])
    }
    expect(cardsOfStage([null, C({ id: 'x', phase: 7 as unknown as string }), C({ id: 'y' })] as unknown as Card[], 'build')).toEqual([])
    expect(ids(cardsOfStage([C({ id: 'z', phase: 'Build' }), C({ id: 'w', phase: 'build' })], 'build'))).toEqual(['w'])
  })
  test('panel lanes of canonical cards land on the same stages, lane marks and mixed flag', () => {
    const lanesOf = (cards: Card[]) => computeWorkstreamPanels(cards, [spawn])[0]?.lanes ?? []
    const legacy = lanesOf(round)
    const canon = lanesOf(round.map(canonical))
    expect(canon.map(l => l.phase)).toEqual(['verify-code', 'verify-code', 'verify-behavior'])
    expect(canon.map(l => stageOfPhase(l.phase))).toEqual(legacy.map(l => stageOfPhase(l.phase)))
    expect(canon.map(l => stageOfPhase(l.phase))).toEqual(['code', 'code', 'behavior'])
    for (const ph of ['verify-diff', 'verify-blackbox', 'verify-code', 'verify-behavior']) expect(laneMarks(canon, ph)).toEqual(laneMarks(legacy, ph))
    expect(laneMarks(canon, 'verify-diff').map(m => m.vendor)).toEqual(['A', 'B'])
    expect(mixedPhases(canon)).toBe(true)
    expect(mixedPhases(canon.slice(0, 2))).toBe(false)
    expect(mixedPhases(legacy)).toBe(true)
    expect(mixedPhases([{ phase: 'verify-code' }, { phase: 'verify-diff' }])).toBe(false)
    expect(mixedPhases([{ phase: 'verify-code' }, { phase: 'verify-behavior' }])).toBe(true)
    expect(mixedPhases([{ phase: 'build' }, {}])).toBe(true)
    const rawLanes = [{ phase: 'verify-code', vendor: 'A', status: 'done', bucket: 'pass' }, { phase: 'verify-diff', vendor: 'B', status: 'done', bucket: 'reject' }, { phase: 'verify-behavior', vendor: 'C', status: 'running' }]
    const marks: LaneMark[] = [{ vendor: 'A', mark: '✓', tone: 'ok' }, { vendor: 'B', mark: '✕', tone: 'bad' }]
    expect(laneMarks(rawLanes, 'verify-diff')).toEqual(laneMarks(rawLanes, 'verify-code'))
    expect(laneMarks(rawLanes, 'verify-blackbox')).toEqual([{ vendor: 'C', mark: '…', tone: 'run' }])
    expect(laneMarks(rawLanes, 'verify-diff')).toEqual(marks)
    expect(laneMarks([{ phase: 7 }, null], 'verify-diff')).toEqual([])
  })
})

describe('Build-to-Build Unit ownership: targetless Build children across eras', () => {
  const OWNERS = { pr: { pr: { repo: 'Acme/API', number: 7 } }, local: { local_target: { branch: 'feat/x' } } } as const
  const OWNER_KEY = { pr: 'pr:acme/api#7', local: 'local:feat/x' } as const
  const BUILDS = ['implement', 'build'] as const
  // [parent stamp, child stamp, child inherits the owner Unit]
  const STAMPS: ReadonlyArray<readonly [string | undefined, string | undefined, boolean]> = [
    [undefined, undefined, false], ['u1', 'u1', true], ['U1 ', 'u1', true], [undefined, 'u1', false], ['u1', undefined, false], ['u1', 'u2', false],
  ]
  const scenario = (target: keyof typeof OWNERS, pPhase: string, cPhase: string, vPhase: string, pUnit?: string, cUnit?: string) => {
    const parent = C({ id: 'p', phase: pPhase, ...OWNERS[target], created_at: 1, ...(pUnit ? { unit: pUnit } : {}) })
    const rejected = C({ id: 'v', phase: vPhase, verdict: 'reject', status: 'done', ...OWNERS[target], parents: ['p'], created_at: 2 })
    const child = C({ id: 'c', phase: cPhase, parents: ['p'], created_at: 3, ...(cUnit ? { unit: cUnit } : {}) })
    const cards = [parent, rejected, child]
    const byId = new Map(cards.map(c => [c.id, c]))
    const sameUnit = cards.filter(c => deliveryUnitKey(c, byId) === deliveryUnitKey(rejected, byId))
    return { child: deliveryUnitKey(child, byId), owner: deliveryUnitKey(parent, byId), superseded: isSupersededVerdict(rejected, sameUnit), unresolved: isUnresolvedReject(rejected, cards) }
  }
  for (const target of ['pr', 'local'] as const) {
    for (const [pUnit, cUnit, inherits] of STAMPS) {
      test(`${target} owner, stamps ${String(pUnit)}/${String(cUnit)}: legacy, canonical and mixed eras agree`, () => {
        for (const pPhase of BUILDS) for (const cPhase of BUILDS) for (const vPhase of ['verify-diff', 'verify-code']) {
          const got = scenario(target, pPhase, cPhase, vPhase, pUnit, cUnit)
          const ctx = `${pPhase}->${cPhase} (${vPhase})`
          expect([ctx, got.owner]).toEqual([ctx, OWNER_KEY[target]])
          expect([ctx, got.child]).toEqual([ctx, inherits ? OWNER_KEY[target] : 'card:c'])
          expect([ctx, got.superseded, got.unresolved]).toEqual([ctx, inherits, !inherits])
        }
      })
    }
  }
  test('a targetless Build child of an unowned Build parent still joins its Unit in every era', () => {
    for (const pPhase of BUILDS) for (const cPhase of BUILDS) {
      const parent = C({ id: 'p', phase: pPhase, created_at: 1 })
      const child = C({ id: 'c', phase: cPhase, parents: ['p'], created_at: 2 })
      const byId = new Map([parent, child].map(c => [c.id, c]))
      expect([pPhase, cPhase, deliveryUnitKey(child, byId)]).toEqual([pPhase, cPhase, 'card:p'])
    }
  })
})
