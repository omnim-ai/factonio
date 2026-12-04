import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { PanelMember, PhaseModel } from '../types/domain'
import {
  DEFAULT_AUX_MODEL_ROUTE, SPARK, auxModelRoute, canonicalParam, dayKeyOfMs, finiteOrNull, fmtAgo, fmtCount, fmtDur, fmtIdle, fmtKiB, fmtPct,
  fmtShortDate, fmtTime, fmtTrailClock, formatPhaseModelLabel, groupBy, hasCustomModelSource, isStandardModelSource, low, maxOf,
  panelMemberVendorPill, passDomain, phaseDisplayLabel, plural, ptsDelta, resolvePageTab, shortSha, sparkPath, sparkPoints, sparkX,
  statusPillSummary, statusPillView, trailMs, utf8Bytes, verdictTone, wsName, kebabSlug,
} from './formatters'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1105, numRuns: 100 } as const

describe('routes and labels', () => {
  test('auxModelRoute / default route', () => {
    expect(auxModelRoute('verify')).toBe('/settings?tab=config:model&aux=factonio_verify')
    expect(auxModelRoute('build')).toBe('/settings?tab=config:model&aux=factonio_build')
    expect(auxModelRoute('')).toBe('/settings?tab=config:model&aux=factonio_')
    expect(DEFAULT_AUX_MODEL_ROUTE).toBe('/settings?tab=config:model&aux=factonio_define')
  })
  test('phaseDisplayLabel maps glossary slugs and passes others through', () => {
    expect(phaseDisplayLabel('implement')).toBe('build')
    expect(phaseDisplayLabel('verify-diff')).toBe('code check')
    expect(phaseDisplayLabel('verify-blackbox')).toBe('behavior check')
    expect([phaseDisplayLabel('build'), phaseDisplayLabel('verify-code'), phaseDisplayLabel('verify-behavior')]).toEqual(['build', 'code check', 'behavior check'])
    expect(phaseDisplayLabel('define')).toBe('define')
    expect(phaseDisplayLabel('toString')).toBe('toString')
    expect(phaseDisplayLabel('')).toBe('')
    expect(phaseDisplayLabel(null)).toBe('')
    expect(phaseDisplayLabel(42)).toBe('')
    expect(phaseDisplayLabel(['implement'])).toBe('')
  })
  test('resolvePageTab', () => {
    expect(resolvePageTab('repositories', null)).toBe('repositories')
    expect(resolvePageTab('  Decisions ', undefined)).toBe('decisions')
    expect(resolvePageTab('OVERVIEW', 'x')).toBe('overview')
    expect(resolvePageTab('nope', 'workstream')).toBe('decisions')
    expect(resolvePageTab('nope', '  ')).toBe('overview')
    expect(resolvePageTab('nope', '')).toBe('overview')
    expect(resolvePageTab(null, 'acme')).toBe('decisions')
    expect(resolvePageTab(['decisions'], 7)).toBe('overview')
    expect(resolvePageTab(undefined, undefined)).toBe('overview')
  })
  test('formatPhaseModelLabel', () => {
    expect(formatPhaseModelLabel({ provider: 'anthropic', model: 'opus' })).toBe('anthropic/opus')
    expect(formatPhaseModelLabel({ model: 'opus' })).toBe('opus')
    expect(formatPhaseModelLabel({ provider: 'anthropic' })).toBe('(profile default)')
    expect(formatPhaseModelLabel({ provider: 'anthropic', model: '' })).toBe('(profile default)')
    expect(formatPhaseModelLabel({ provider: '', model: 'm' })).toBe('m')
    expect(formatPhaseModelLabel(null)).toBe('(profile default)')
    expect(formatPhaseModelLabel(undefined)).toBe('(profile default)')
    expect(formatPhaseModelLabel({} as PhaseModel)).toBe('(profile default)')
  })
})

describe('model sources', () => {
  test('isStandardModelSource', () => {
    for (const s of [undefined, null, '', '   ', 'unset', ' unset ', 'off', ' off ', 'profile:x', 'profile:', 'auxiliary.factonio_define', 7]) expect(isStandardModelSource('define', s)).toBe(true)
    for (const s of ['custom', 'auxiliary.factonio_design', 'Unset', 'Off', 'offline', 'xprofile:a', 'auxiliary.factonio_define2']) expect(isStandardModelSource('define', s)).toBe(false)
    // The opt-in Summary slot: Off and its own auxiliary slot are standard; a repo override is custom.
    for (const s of ['off', 'auxiliary.factonio_summary']) expect(isStandardModelSource('summary', s)).toBe(true)
    expect(isStandardModelSource('summary', 'repo:acme.models.summary')).toBe(false)
    // Build's own canonical slot and its historical `factonio_implement` route are both standard; only Build reads the latter.
    for (const s of ['auxiliary.factonio_build', 'auxiliary.factonio_implement', ' auxiliary.factonio_implement ']) expect(isStandardModelSource('build', s)).toBe(true)
    for (const s of ['auxiliary.factonio_implement2', 'repo:acme.models.implement']) expect(isStandardModelSource('build', s)).toBe(false)
    for (const p of ['define', 'verify', 'implement', 'constructor']) expect(isStandardModelSource(p, 'auxiliary.factonio_implement')).toBe(p === 'implement')
    expect(hasCustomModelSource({ build: { source: 'auxiliary.factonio_implement' } })).toBe(false)
    expect(hasCustomModelSource({ summary: { source: 'off' } })).toBe(false)
    expect(hasCustomModelSource({ summary: { source: 'repo:acme.models.summary' } })).toBe(true)
  })
  test('hasCustomModelSource', () => {
    expect(hasCustomModelSource(null)).toBe(false)
    expect(hasCustomModelSource('x')).toBe(false)
    expect(hasCustomModelSource({})).toBe(false)
    expect(hasCustomModelSource({ define: { source: 'unset' }, verify: { source: 'auxiliary.factonio_verify' } })).toBe(false)
    expect(hasCustomModelSource({ watchdog: { source: 'cli' } })).toBe(true)
    expect(hasCustomModelSource({ design: { source: 'auxiliary.factonio_define' } })).toBe(true)
    expect(hasCustomModelSource({ other: { source: 'cli' } })).toBe(false)
  })
  test('panelMemberVendorPill', () => {
    const m = (x: object) => x as PanelMember
    expect(panelMemberVendorPill(null, [])).toEqual({ text: 'unknown', warn: true })
    expect(panelMemberVendorPill(undefined, undefined)).toEqual({ text: 'unknown', warn: true })
    expect(panelMemberVendorPill(m({ vendor: '' }), [])).toEqual({ text: 'unknown', warn: true })
    expect(panelMemberVendorPill(m({ vendor: 'openai' }), ['openai'])).toEqual({ text: 'openai · dup', warn: true })
    expect(panelMemberVendorPill(m({ vendor: 'openai' }), 'openai')).toEqual({ text: 'openai', warn: false })
    expect(panelMemberVendorPill(m({ vendor: 'OpenAI', label: 'openai/gpt' }), [])).toBeNull()
    expect(panelMemberVendorPill(m({ vendor: 'openai', label: 'OPENAI/gpt' }), [])).toBeNull()
    expect(panelMemberVendorPill(m({ vendor: 'openai', label: 'openai' }), [])).toEqual({ text: 'openai', warn: false })
    expect(panelMemberVendorPill(m({ vendor: 'openai', label: 'x/openai/' }), [])).toEqual({ text: 'openai', warn: false })
    expect(panelMemberVendorPill(m({ vendor: 'openai' }), null)).toEqual({ text: 'openai', warn: false })
    expect(panelMemberVendorPill(m({ vendor: 'Stryker was here' }), 'x')).toEqual({ text: 'Stryker was here', warn: false })
    expect(panelMemberVendorPill(m({ vendor: 5 }), [])).toEqual({ text: '5', warn: false })
  })
})

describe('durations and numbers', () => {
  test('fmtDur', () => {
    expect(fmtDur(null)).toBe('—')
    expect(fmtDur(undefined)).toBe('—')
    expect(fmtDur(Number.NaN)).toBe('—')
    expect(fmtDur(0)).toBe('0s')
    expect(fmtDur(59.4)).toBe('59s')
    expect(fmtDur(59.5)).toBe('1m 0s')
    expect(fmtDur(60)).toBe('1m 0s')
    expect(fmtDur(61)).toBe('1m 1s')
    expect(fmtDur(3599)).toBe('59m 59s')
    expect(fmtDur(3600)).toBe('1h 0m')
    expect(fmtDur(3661)).toBe('1h 1m')
    expect(fmtDur(7325)).toBe('2h 2m')
    expect(fmtDur(-5)).toBe('-5s')
  })
  test('fmtPct', () => {
    expect(fmtPct(null)).toBe('—')
    expect(fmtPct(undefined)).toBe('—')
    expect(fmtPct(Number.NaN)).toBe('—')
    expect(fmtPct(0)).toBe('0%')
    expect(fmtPct(0.125)).toBe('13%')
    expect(fmtPct(1)).toBe('100%')
  })
  test('plural', () => {
    expect(plural(1, 'card', 'cards')).toBe('1 card')
    expect(plural(0, 'card', 'cards')).toBe('0 cards')
    expect(plural(2, 'card', 'cards')).toBe('2 cards')
  })
  test('fmtIdle', () => {
    expect(fmtIdle(undefined)).toBe('0s')
    expect(fmtIdle('abc')).toBe('0s')
    expect(fmtIdle(-30)).toBe('0s')
    expect(fmtIdle('59')).toBe('59s')
    expect(fmtIdle(59.6)).toBe('1m')
    expect(fmtIdle(60)).toBe('1m')
    expect(fmtIdle(89)).toBe('1m')
    expect(fmtIdle(90)).toBe('2m')
    expect(fmtIdle(3599)).toBe('60m')
    expect(fmtIdle(3600)).toBe('1h 0m')
    expect(fmtIdle(3600 + 29)).toBe('1h 0m')
    expect(fmtIdle(3600 + 30)).toBe('1h 1m')
    expect(fmtIdle(7200 + 1800)).toBe('2h 30m')
  })
  test('low / shortSha / fmtKiB / fmtCount / utf8Bytes / ptsDelta', () => {
    expect(low('  AbC ')).toBe('abc')
    expect(low(null)).toBe('')
    expect(low(undefined)).toBe('')
    expect(low(0)).toBe('0')
    expect(low(false)).toBe('false')
    expect(shortSha('0123456789abcdef')).toBe('0123456789ab')
    expect(shortSha('abc')).toBe('abc')
    expect(shortSha(null)).toBe('')
    expect(shortSha(0)).toBe('')
    expect(fmtKiB(2048)).toBe('2.0 KiB')
    expect(fmtKiB(1536)).toBe('1.5 KiB')
    expect(fmtKiB(-10)).toBe('0.0 KiB')
    expect(fmtKiB('x')).toBe('0.0 KiB')
    expect(fmtCount(3)).toBe('3')
    expect(fmtCount(0)).toBe('0')
    expect(fmtCount('3')).toBe('—')
    expect(fmtCount(Number.POSITIVE_INFINITY)).toBe('—')
    expect(fmtCount(Number.NaN)).toBe('—')
    expect(utf8Bytes('abc')).toBe(3)
    expect(utf8Bytes('é')).toBe(2)
    expect(utf8Bytes('😀')).toBe(4)
    expect(utf8Bytes('')).toBe(0)
    expect(utf8Bytes(null)).toBe(4)
    // Lone surrogates encode as U+FFFD (3 bytes) via TextEncoder; the fallback path would throw.
    expect(utf8Bytes('\uD800')).toBe(3)
    expect(ptsDelta(0.123)).toBe('12 pts')
    expect(ptsDelta(-0.5)).toBe('50 pts')
    expect(ptsDelta(0)).toBe('0 pts')
  })
  test('finiteOrNull / passDomain / maxOf', () => {
    expect(finiteOrNull(1.5)).toBe(1.5)
    expect(finiteOrNull(0)).toBe(0)
    for (const v of [Number.NaN, Number.NEGATIVE_INFINITY, '1', null, undefined]) expect(finiteOrNull(v)).toBeNull()
    expect(passDomain([])).toEqual([0.6, 1])
    expect(passDomain([0.6, null, undefined, 0.9])).toEqual([0.6, 1])
    expect(passDomain([0.59])).toEqual([0, 1])
    expect(passDomain([null, 0])).toEqual([0, 1])
    expect(maxOf([])).toBe(0)
    expect(maxOf([null, undefined])).toBe(0)
    expect(maxOf([-5, null])).toBe(0)
    expect(maxOf([3, null, 7, 2])).toBe(7)
  })
  test('property: fmtDur sub-minute is plain seconds, otherwise m/h form', () => {
    fc.assert(fc.property(fc.integer({ min: 0, max: 200_000 }), s => {
      const out = fmtDur(s)
      if (s < 60) expect(out).toBe(`${s}s`)
      else if (s < 3600) expect(out).toBe(`${Math.floor(s / 60)}m ${s % 60}s`)
      else expect(out).toBe(`${Math.floor(s / 3600)}h ${Math.floor(s / 60) % 60}m`)
    }), FC)
  })
  test('property: utf8Bytes matches TextEncoder', () => {
    fc.assert(fc.property(fc.string({ unit: 'binary', maxLength: 8 }), s => utf8Bytes(s) === new TextEncoder().encode(s).length), FC)
  })
})

describe('timestamps', () => {
  test('trailMs', () => {
    expect(trailMs('2026-01-02T03:04:05.123456Z')).toBe(Date.UTC(2026, 0, 2, 3, 4, 5, 123))
    expect(trailMs('2026-01-02T03:04:05.123Z')).toBe(Date.UTC(2026, 0, 2, 3, 4, 5, 123))
    expect(trailMs('2026-01-02T03:04:05Z')).toBe(Date.UTC(2026, 0, 2, 3, 4, 5))
    expect(trailMs('2026-01-02T03:04:05.123456+05:00')).toBe(Date.UTC(2026, 0, 1, 22, 4, 5, 123))
    expect(trailMs('2026-01-02T03:04:05.123+05:00')).toBe(Date.UTC(2026, 0, 1, 22, 4, 5, 123))
    expect(trailMs('garbage')).toBeNull()
    expect(trailMs('')).toBeNull()
    expect(trailMs(null)).toBeNull()
    expect(trailMs(undefined)).toBeNull()
  })
  test('fmtTrailClock / fmtShortDate match local formatting', () => {
    const ts = '2026-03-04T05:06:07.999999Z'
    const d = new Date(Date.UTC(2026, 2, 4, 5, 6, 7, 999))
    expect(fmtTrailClock(ts)).toBe(d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false }))
    expect(fmtTrailClock('nope')).toBe('—')
    expect(fmtShortDate(ts)).toBe(d.toLocaleDateString([], { month: 'short', day: 'numeric' }))
    expect(fmtShortDate(null)).toBe('—')
  })
  test('fmtTime', () => {
    expect(fmtTime(null)).toBe('—')
    expect(fmtTime(undefined)).toBe('—')
    expect(fmtTime(0)).toBe('—')
    expect(fmtTime(1_700_000_000)).toBe(new Date(1_700_000_000_000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }))
  })
  test('fmtAgo with explicit now', () => {
    const base = Date.UTC(2026, 0, 1)
    const ts = new Date(base).toISOString()
    const at = (min: number) => fmtAgo(ts, base + min * 60000)
    expect(fmtAgo('bad', base)).toBe('')
    expect(fmtAgo(null, base)).toBe('')
    expect(at(0)).toBe('just now')
    expect(at(0.49)).toBe('just now')
    expect(at(-5)).toBe('just now')
    expect(at(0.5)).toBe('1m ago')
    expect(at(1)).toBe('1m ago')
    expect(at(59)).toBe('59m ago')
    expect(at(60)).toBe('1h 0m ago')
    expect(at(125)).toBe('2h 5m ago')
    expect(at(1439)).toBe('23h 59m ago')
    expect(at(1440)).toBe('1d ago')
    expect(at(1440 * 3 + 100)).toBe('3d ago')
  })
  test('fmtAgo defaults now to the current time', () => {
    expect(fmtAgo(new Date(Date.now() - 5 * 60000).toISOString())).toBe('5m ago')
    expect(fmtAgo(new Date(Date.now()).toISOString())).toBe('just now')
  })
  test('dayKeyOfMs uses local calendar with zero padding', () => {
    expect(dayKeyOfMs(new Date(2026, 0, 5, 12).getTime())).toBe('2026-01-05')
    expect(dayKeyOfMs(new Date(2025, 11, 31, 23, 59).getTime())).toBe('2025-12-31')
    expect(dayKeyOfMs(new Date(2026, 9, 10, 0, 0).getTime())).toBe('2026-10-10')
  })
})

describe('sparkline', () => {
  test('constants and sparkX', () => {
    expect(SPARK).toEqual({ W: 240, H: 56, PX: 4, PT: 6, PB: 6 })
    expect(sparkX(0, 1)).toBe(120)
    expect(sparkX(0, 2)).toBe(4)
    expect(sparkX(1, 2)).toBe(236)
    expect(sparkX(1, 3)).toBe(120)
    expect(sparkX(1, 5)).toBe(62)
  })
  test('sparkPoints', () => {
    expect(sparkPoints([], 0, 1)).toEqual([])
    expect(sparkPoints([0.5], 0, 1)).toEqual([[120, 28]])
    expect(sparkPoints([0, null, 1], 0, 1)).toEqual([[4, 50], null, [236, 6]])
    expect(sparkPoints([2, 'x', Number.NaN], 2, 2)).toEqual([[4, 50], null, null])
    expect(sparkPoints([1, 3], 1, 4)).toEqual([[4, 50], [236, 20.7]])
    expect(sparkPoints([0.25, 0.75], 0, 1)).toEqual([[4, 39], [236, 17]])
  })
  test('sparkPath', () => {
    expect(sparkPath([])).toBe('')
    expect(sparkPath([null, undefined])).toBe('')
    expect(sparkPath([[1, 2]])).toBe('M1,2')
    expect(sparkPath([[1, 2], [3, 4], [5, 6]])).toBe('M1,2 L3,4 L5,6')
    expect(sparkPath([[1, 2], null, [3, 4], [5, 6]])).toBe('M1,2 M3,4 L5,6')
    expect(sparkPath([null, [1, 2], undefined, [3, 4]])).toBe('M1,2 M3,4')
  })
  test('property: points stay inside the viewport for values within [lo, hi]', () => {
    fc.assert(fc.property(fc.array(fc.option(fc.double({ min: 0, max: 1, noNaN: true }), { nil: null }), { maxLength: 10 }), vals => {
      const pts = sparkPoints(vals, 0, 1)
      expect(pts.length).toBe(vals.length)
      pts.forEach((p, i) => {
        expect(p === null).toBe(vals[i] === null)
        if (p) {
          expect(p[0] >= SPARK.PX && p[0] <= SPARK.W - SPARK.PX).toBe(true)
          expect(p[1] >= SPARK.PT && p[1] <= SPARK.H - SPARK.PB).toBe(true)
        }
      })
      const segs = sparkPath(pts).split(' ').filter(Boolean)
      expect(segs.length).toBe(pts.filter(Boolean).length)
    }), FC)
  })
})

describe('verdicts, grouping, workspaces', () => {
  test('verdictTone', () => {
    for (const v of ['reject', 'FAIL', 'block', 'changes_requested']) expect(verdictTone(v)).toBe('reject')
    expect(verdictTone('Pass')).toBe('pass')
    expect(verdictTone('INCONCLUSIVE')).toBe('warn')
    expect(verdictTone('maybe')).toBeNull()
    expect(verdictTone('')).toBeNull()
    expect(verdictTone(null)).toBeNull()
    expect(verdictTone(0)).toBeNull()
  })
  test('groupBy keeps first-seen key order and item order', () => {
    const g = groupBy(['apple', 'bob', 'avocado', 'cat', 'banana'], s => s[0])
    expect([...g.entries()]).toEqual([['a', ['apple', 'avocado']], ['b', ['bob', 'banana']], ['c', ['cat']]])
    expect(groupBy([], x => x).size).toBe(0)
    expect([...groupBy([1, 2, 3], () => 0).entries()]).toEqual([[0, [1, 2, 3]]])
  })
  test('property: groupBy partitions the input', () => {
    fc.assert(fc.property(fc.array(fc.integer({ min: 0, max: 20 }), { maxLength: 15 }), xs => {
      const g = groupBy(xs, x => x % 3)
      expect([...g.values()].flat().sort((a, b) => a - b)).toEqual([...xs].sort((a, b) => a - b))
      for (const [k, v] of g) for (const x of v) expect(x % 3).toBe(k)
    }), FC)
  })
  test('wsName', () => {
    expect(wsName(null, ['a/b'])).toEqual({ repo: null, slug: 'Ungrouped' })
    expect(wsName(undefined, [])).toEqual({ repo: null, slug: 'Ungrouped' })
    expect(wsName('', ['a/b'])).toEqual({ repo: null, slug: 'Ungrouped' })
    expect(wsName('tozes-factonio-improve-sidebar', ['x/y', 'tozes/factonio'])).toEqual({ repo: 'factonio', slug: 'improve-sidebar' })
    expect(wsName('tozes-factonio-', ['tozes/factonio'])).toEqual({ repo: null, slug: 'tozes-factonio-' })
    expect(wsName('tozes-factonio-x', ['tozes/factonio'])).toEqual({ repo: 'factonio', slug: 'x' })
    expect(wsName('tozes-factonio-x', ['tozes', '/factonio', 'tozes/', 7])).toEqual({ repo: null, slug: 'tozes-factonio-x' })
    expect(wsName('a-b-c', ['a/b/z'])).toEqual({ repo: 'b', slug: 'c' })
    expect(wsName('omnim-ai-factonio-sidebar', ['Omnim-AI/Factonio'])).toEqual({ repo: 'Factonio', slug: 'sidebar' })
    expect(wsName('acme-my-repo-fix', ['acme/My.Repo'])).toEqual({ repo: 'My.Repo', slug: 'fix' })
    expect(wsName('x-fix', ['../x', 'x/..', null, undefined])).toEqual({ repo: null, slug: 'x-fix' })
    expect(wsName('x--fix', ['x/..'])).toEqual({ repo: null, slug: 'x--fix' })
    expect(wsName('-x-fix', ['../x'])).toEqual({ repo: null, slug: '-x-fix' })
    expect(wsName('acme-my--repo-fix', ['acme/my--repo'])).toEqual({ repo: 'my--repo', slug: 'fix' })
  })

  test('kebabSlug mirrors validators.make_workstream', () => {
    expect(kebabSlug('Omnim-AI/Fact__onio..')).toBe('omnim-ai-fact-onio')
    expect(kebabSlug('--a b--')).toBe('a-b')
    expect(kebabSlug('!!')).toBe('')
    expect(wsName('a-b-c', ['a/c', 'a/b'])).toEqual({ repo: 'b', slug: 'c' })
    expect(wsName('a-b-c', [])).toEqual({ repo: null, slug: 'a-b-c' })
    // Malformed repos are skipped rather than matched as "owner-undefined-" or "-name-".
    expect(wsName('tozes-undefined-x', ['tozes'])).toEqual({ repo: null, slug: 'tozes-undefined-x' })
    expect(wsName('-factonio-x', ['/factonio'])).toEqual({ repo: null, slug: '-factonio-x' })
  })
})

describe('canonicalParam (?workstream= deep links, historical ?tenant= read-only)', () => {
  const p = (q: string) => canonicalParam(new URLSearchParams(q), 'workstream', 'tenant')
  test('canonical first, the legacy key only when the canonical one is absent', () => {
    expect(p('workstream=ws-a')).toBe('ws-a')
    expect(p('tenant=ws-old')).toBe('ws-old')
    expect(p('workstream=ws-a&tenant=ws-old')).toBe('ws-a')
    expect(p('tenant=ws-old&workstream=ws-a')).toBe('ws-a')
  })
  test('a present blank canonical key fails closed; nothing present is null', () => {
    expect(p('workstream=&tenant=ws-old')).toBeNull()
    expect(p('tab=decisions')).toBeNull()
    expect(p('tenant=')).toBeNull()
  })
})

describe('statusPillView', () => {
  const OPEN = 'Show Factonio sidebar'
  const busy = { counts: { running: 2, unresolved_attention: 0 } }
  const urgent = { counts: { running: 0, unresolved_attention: 3 } }
  test('fresh or loading: the summary, unchanged', () => {
    expect(statusPillView(busy, false, null)).toEqual({ dot: 'green', label: 'Factonio 2 run · 0 attn', title: OPEN, state: 'ok' })
    expect(statusPillView(undefined, false, { status: 500 })).toEqual({ dot: 'muted', label: 'Factonio idle', title: OPEN, state: 'ok' })
    expect(statusPillSummary(busy.counts)).toEqual({ running: 2, attention: 0, dot: 'green', label: 'Factonio 2 run · 0 attn' })
  })
  test('initial failure: amber, unavailable, with the HTTP status or network reason', () => {
    expect(statusPillView(null, true, { status: 503 })).toEqual({ dot: 'amber', label: 'Factonio unavailable', title: `Factonio status unavailable: GET /status returned 503. ${OPEN}`, state: 'error' })
    expect(statusPillView(undefined, true, { status: null }).title).toBe(`Factonio status unavailable: GET /status could not be reached. ${OPEN}`)
    expect(statusPillView(undefined, true, null).title).toBe(`Factonio status unavailable: GET /status could not be reached. ${OPEN}`)
  })
  test('failed refresh: cached counts marked stale, red kept for attention, amber otherwise', () => {
    expect(statusPillView(urgent, true, { status: 502 })).toEqual({ dot: 'red', label: 'Factonio 0 run · 3 attn · stale', title: `Couldn’t refresh Factonio status: GET /status returned 502; showing the last known counts. ${OPEN}`, state: 'stale' })
    expect(statusPillView(busy, true, null)).toEqual({ dot: 'amber', label: 'Factonio 2 run · 0 attn · stale', title: `Couldn’t refresh Factonio status: GET /status could not be reached; showing the last known counts. ${OPEN}`, state: 'stale' })
    expect(statusPillView({}, true, null)).toMatchObject({ dot: 'amber', label: 'Factonio idle · stale', state: 'stale' })
  })
  test('property: the stale label always extends the fresh one and never drops a red dot', () => {
    fc.assert(fc.property(fc.nat(9), fc.nat(9), (running, attn) => {
      const data = { counts: { running, unresolved_attention: attn } }
      const fresh = statusPillView(data, false, null)
      const stale = statusPillView(data, true, { status: 500 })
      return stale.label === `${fresh.label} · stale` && (fresh.dot === 'red') === (stale.dot === 'red') && stale.dot !== 'green'
    }), FC)
  })
})
