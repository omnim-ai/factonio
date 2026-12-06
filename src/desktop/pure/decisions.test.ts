import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { TrailDecision } from '../types/domain'
import { HUMAN_PHASE_OPTIONS, decisionAttribution, decisionPresetOptions, formatDecisionCountMeta, groupRepoFilterOptions, inspectorJson, inspectorRows, isDecisionPreset, isRiskyDecision, logDecisionDraft, mergeDecisionPages, trailFilterPath, trailQueryPlan, withFilteredPage } from './decisions'
import { trailPath } from './trail'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 4402, numRuns: 150 } as const

describe('HUMAN_PHASE_OPTIONS', () => {
  test('Title Case labels over canonical lowercase wire values', () => {
    expect(HUMAN_PHASE_OPTIONS).toEqual([
      ['define', 'Define'], ['design', 'Design'], ['build', 'Build'], ['verify', 'Verify'], ['publish', 'Publish'], ['gate', 'Gate'],
      ['merge', 'Merge'], ['intake', 'Intake'], ['harness', 'Harness'], ['eval', 'Eval'], ['escape', 'Escape'], ['watchdog', 'Watchdog'], ['retro', 'Retro']
    ])
  })
})

describe('decision presets', () => {
  test('human labels map to canonical snake_case codes', () => {
    expect(decisionPresetOptions()).toEqual([
      { code: 'approve_design', label: 'Approve design' },
      { code: 'request_design_revision', label: 'Request design revision' },
      { code: 'override_gate', label: 'Override merge gate' },
      { code: 'accept_risk', label: 'Accept risk' },
      { code: 'start_workstream', label: 'Start workstream' }
    ])
  })
  test('isDecisionPreset accepts only preset codes', () => {
    for (const c of ['approve_design', 'override_gate', 'accept_risk']) expect(isDecisionPreset(c)).toBe(true)
    for (const c of ['', 'note', 'Override merge gate', ' override_gate', null, undefined, 3]) expect(isDecisionPreset(c)).toBe(false)
  })
  test('overrides and accepted risks are risky; everything else is not', () => {
    for (const c of ['override_gate', 'override_stall_detected', ' override_gate ', 'accept_risk', ' accept_risk']) expect(isRiskyDecision(c)).toBe(true)
    for (const c of ['approve_design', 'note', 'gate_override', 'accept_risk_later', 'override', '', null, 7]) expect(isRiskyDecision(c)).toBe(false)
  })
})

describe('decisionAttribution', () => {
  test('names the actor and the target scope', () => {
    expect(decisionAttribution({})).toBe('Logging as human · no repository or workstream')
    expect(decisionAttribution({ repo: ' acme-api ' })).toBe('Logging as human · acme-api')
    expect(decisionAttribution({ workstream: 'ws-1' })).toBe('Logging as human · ws-1')
    expect(decisionAttribution({ repo: 'acme-api', workstream: 'ws-1' })).toBe('Logging as human · acme-api / ws-1')
    expect(decisionAttribution({ repo: '  ', workstream: 5 })).toBe('Logging as human · no repository or workstream')
  })
})

describe('logDecisionDraft', () => {
  test('a new decision starts with an empty phase and the scoped workstream', () => {
    expect(logDecisionDraft(null, 'ws-1')).toEqual({ phase: '', decision: '', why: '', result: '', repo: '', workstream: 'ws-1', card_id: '', evidence: '', confirm: false })
    expect(logDecisionDraft(null, null).workstream).toBe('')
  })
  test('a correction keeps a loggable target phase and drops any other', () => {
    const target = (phase: unknown): TrailDecision => ({ id: 'd_1', phase: phase as string, decision: 'stall_detected', repo_slug: 'acme', workstream: 'ws', card_id: 't_1' })
    expect(logDecisionDraft(target('watchdog'), '')).toMatchObject({ phase: 'watchdog', decision: 'override_stall_detected', repo: 'acme', workstream: 'ws', card_id: 't_1' })
    expect(logDecisionDraft(target('verify-diff'), '').phase).toBe('')
    expect(logDecisionDraft(target(null), '').phase).toBe('')
    expect(logDecisionDraft(target(7), '').phase).toBe('')
  })
})

describe('groupRepoFilterOptions', () => {
  test('registered repositories first, other trail slugs after, input order kept', () => {
    expect(groupRepoFilterOptions(['a', 'b', 'legacy', 'z'], ['z', 'a', 'unseen'])).toEqual({ registered: ['a', 'z'], other: ['b', 'legacy'] })
    expect(groupRepoFilterOptions([], ['a'])).toEqual({ registered: [], other: [] })
    expect(groupRepoFilterOptions(['a'], [])).toEqual({ registered: [], other: ['a'] })
  })
  test('property: a partition of the options', () => {
    fc.assert(fc.property(fc.uniqueArray(fc.string({ maxLength: 4 })), fc.array(fc.string({ maxLength: 4 })), (opts, reg) => {
      const g = groupRepoFilterOptions(opts, reg)
      const set = new Set(reg)
      return g.registered.length + g.other.length === opts.length && g.registered.every(o => set.has(o)) && g.other.every(o => !set.has(o)) &&
        [...g.registered, ...g.other].sort().join('\0') === [...opts].sort().join('\0')
    }), FC)
  })
})

describe('formatDecisionCountMeta', () => {
  test('unambiguous shown / hidden phrasing; zero parts are omitted', () => {
    expect(formatDecisionCountMeta({ shown: 14, routineHidden: 10, supersededHidden: 2 })).toBe('14 shown · 10 routine, 2 superseded hidden')
    expect(formatDecisionCountMeta({ shown: 14, routineHidden: 10, supersededHidden: 0 })).toBe('14 shown · 10 routine hidden')
    expect(formatDecisionCountMeta({ shown: 3, supersededHidden: 1 })).toBe('3 shown · 1 superseded hidden')
    expect(formatDecisionCountMeta({ shown: 14 })).toBe('14 shown')
    expect(formatDecisionCountMeta()).toBe('0 shown')
  })
  test('malformed counts read as zero', () => {
    expect(formatDecisionCountMeta({ shown: -1, routineHidden: 1.5, supersededHidden: Number.NaN })).toBe('0 shown')
    expect(formatDecisionCountMeta({ shown: '4', routineHidden: Number.POSITIVE_INFINITY, supersededHidden: 2 ** 53 })).toBe('0 shown')
    expect(formatDecisionCountMeta({ shown: 1, routineHidden: 1 })).toBe('1 shown · 1 routine hidden')
  })
})

describe('inspectorRows', () => {
  const d: TrailDecision = {
    id: 'd_1', ts: '2026-11-30T19:42:07Z', workstream: 'ws', repo_slug: 'acme', phase: 'merge', card_id: '', actor: 'human',
    decision: 'override_gate', why: 'Because.', result: 'approved', supersedes_id: null,
    evidence: { pr_number: 68, head_sha: 'abc', nested: { a: 1, b: [2] }, tainted: { holdout_x: 2 }, blank: '  ', none: null, holdout_case: 'x', note: 'see holdout/a' }
  }
  test('evidence first (barrier-safe, non-empty), then labelled non-empty record fields; why is left to the row', () => {
    const rows = inspectorRows(d)
    expect(rows.evidence).toEqual([
      { key: 'evidence.pr_number', label: 'evidence.pr_number', value: '68' },
      { key: 'evidence.head_sha', label: 'evidence.head_sha', value: 'abc' },
      { key: 'evidence.nested', label: 'evidence.nested', value: '{"a":1,"b":[2]}' }
    ])
    expect(rows.meta).toEqual([
      { key: 'id', label: 'Decision ID', value: 'd_1' },
      { key: 'decision', label: 'Decision', value: 'override_gate' },
      { key: 'actor', label: 'Actor', value: 'human' },
      { key: 'repo_slug', label: 'Repository', value: 'acme' },
      { key: 'workstream', label: 'Workstream', value: 'ws' },
      { key: 'ts', label: 'Timestamp', value: '2026-11-30T19:42:07Z' }
    ])
  })
  test('card and supersedes rows appear when set; holdout values are redacted', () => {
    const rows = inspectorRows({ id: 'd_2', card_id: 't_9', supersedes_id: 'd_1', workstream: 'holdout-ws', evidence: null })
    expect(rows.evidence).toEqual([])
    expect(rows.meta).toEqual([
      { key: 'id', label: 'Decision ID', value: 'd_2' },
      { key: 'card_id', label: 'Card ID', value: 't_9' },
      { key: 'workstream', label: 'Workstream', value: '[redacted]' },
      { key: 'supersedes_id', label: 'Supersedes', value: 'd_1' }
    ])
  })
  test('non-object evidence yields no evidence rows', () => {
    expect(inspectorRows({ id: 'd_3', evidence: ['a'] } as unknown as TrailDecision).evidence).toEqual([])
    expect(inspectorRows({ id: 'd_3', evidence: { flag: false, n: 0 } }).evidence.map(r => r.value)).toEqual(['false', '0'])
  })
  test('host-path evidence never reaches the Fields or JSON view (older backend)', () => {
    const hp: TrailDecision = { id: 'd_4', decision: 'bootstrap_verify', evidence: { repo_path: '/home/me/r', files: ['/home/me/r/.factonio/verify.md', '.factonio/harness.json'], acceptance_path: '~/.hermes/a.md', note: 'GET /cards', holdout_x: 1 }, why: 'see holdout/a' }
    expect(inspectorRows(hp).evidence.map(r => [r.key, r.value])).toEqual([['evidence.files', '[".factonio/harness.json"]'], ['evidence.note', 'GET /cards']])
    expect(JSON.parse(inspectorJson(hp))).toStrictEqual({ id: 'd_4', decision: 'bootstrap_verify', evidence: { files: ['.factonio/harness.json'], note: 'GET /cards' } })
    expect(JSON.parse(inspectorJson({ id: 'd_5', evidence: ['/tmp/x'] } as unknown as TrailDecision))).toStrictEqual({ id: 'd_5', evidence: {} })
    expect(JSON.parse(inspectorJson({ id: 'd_6', result: 'ok' }))).toStrictEqual({ id: 'd_6', result: 'ok' })
  })
})

describe('trailFilterPath', () => {
  test('repo and phase are appended, encoded; without them it is exactly trailPath', () => {
    expect(trailFilterPath()).toBe('/trail?limit=200')
    expect(trailFilterPath({ workstream: 'a b', limit: 5, signal: 'key', q: 'x&y' })).toBe(trailPath({ workstream: 'a b', limit: 5, signal: 'key', q: 'x&y' }))
    expect(trailFilterPath({ workstream: 'ws', repo: 'o/r', phase: 'gate', limit: 200, signal: 'all', q: 'pr' })).toBe('/trail?workstream=ws&limit=200&q=pr&repo=o%2Fr&phase=gate')
    expect(trailFilterPath({ repo: '', phase: null })).toBe('/trail?limit=200')
    expect(trailFilterPath({ phase: 'merge' })).toBe('/trail?limit=200&phase=merge')
    expect(trailFilterPath({ repo: 'r' })).toBe('/trail?limit=200&repo=r')
  })
  test('holdout-mentioning or blank filter values are never sent', () => {
    expect(trailFilterPath({ workstream: 'holdout-ws', repo: 'HOLDOUT/x', phase: 'hold\u200bout', q: 'holdout scenario' })).toBe('/trail?limit=200')
    expect(trailFilterPath({ workstream: '  ', q: ' ' })).toBe('/trail?limit=200')
  })
  test('property: every safe filter round-trips through the query string', () => {
    const safe = fc.string({ minLength: 1, maxLength: 8 }).filter(v => !!v.trim() && !/holdout/i.test(v))
    fc.assert(fc.property(safe, safe, safe, safe, (workstream, repo, phase, q) => {
      const p = new URLSearchParams(trailFilterPath({ workstream, repo, phase, q, signal: 'attention', limit: 50 }).slice('/trail?'.length))
      expect([p.get('workstream'), p.get('repo'), p.get('phase'), p.get('q'), p.get('signal'), p.get('limit')]).toEqual([workstream, repo, phase, q, 'attention', '50'])
    }), FC)
  })
})

describe('trailQueryPlan', () => {
  test('unfiltered All view loads only the polled base page', () => {
    const plan = trailQueryPlan({ preset: 'all' })
    expect(plan).toEqual({ basePath: '/trail?limit=200', signalOn: false, signalPath: '/trail?limit=200', signalKey: ['all'], auditPath: '/trail/audit' })
    expect(trailQueryPlan().signalOn).toBe(false)
    expect(trailQueryPlan({ preset: '', workstream: '', repo: null }).signalOn).toBe(false)
  })
  test('any preset, search, other workstream, repository or phase filter adds the server-filtered page', () => {
    expect(trailQueryPlan({ preset: 'key' })).toMatchObject({ signalOn: true, signalPath: '/trail?limit=200&signal=key' })
    expect(trailQueryPlan({ preset: 'all', q: 'pr' })).toMatchObject({ signalOn: true, signalPath: '/trail?limit=200&q=pr' })
    expect(trailQueryPlan({ preset: 'all', workstream: 'old-ws' })).toMatchObject({ signalOn: true, basePath: '/trail?limit=200', signalPath: '/trail?workstream=old-ws&limit=200' })
    expect(trailQueryPlan({ preset: 'all', repo: 'o-r' })).toMatchObject({ signalOn: true, signalPath: '/trail?limit=200&repo=o-r' })
    expect(trailQueryPlan({ preset: 'all', phase: 'gate' })).toMatchObject({ signalOn: true, signalPath: '/trail?limit=200&phase=gate' })
    expect(trailQueryPlan({ preset: 'attention', workstream: 'ws', repo: 'r', phase: 'merge', q: 'x', limit: 250 })).toEqual({
      basePath: '/trail?limit=250', signalOn: true, signalPath: '/trail?workstream=ws&limit=250&signal=attention&q=x&repo=r&phase=merge',
      signalKey: ['attention', 'workstream', 'ws', 'repo', 'r', 'phase', 'merge', 'q', 'x'], auditPath: '/trail/audit'
    })
  })
  test('a route-scoped workstream scopes the base page and audit; the same workstream filter adds nothing', () => {
    const plan = trailQueryPlan({ scoped: 'w s', workstream: 'w s', preset: 'all' })
    expect(plan).toMatchObject({ basePath: '/trail?workstream=w%20s&limit=200', signalOn: false, auditPath: '/trail/audit?workstream=w%20s' })
    expect(plan.signalKey).toEqual(['all', 'workstream', 'w s'])
    expect(trailQueryPlan({ preset: 'key', q: 'graphql' }).signalKey).toEqual(['key', 'q', 'graphql'])
    expect(trailQueryPlan({ scoped: 'ws', preset: 'all' }).signalOn).toBe(false)
    expect(trailQueryPlan({ scoped: 'ws', workstream: 'other', preset: 'all' })).toMatchObject({ signalOn: true, signalPath: '/trail?workstream=other&limit=200' })
    expect(trailQueryPlan({ scoped: 'ws', preset: 'key' }).signalPath).toBe('/trail?workstream=ws&limit=200&signal=key')
  })
  test('property: distinct filter tuples get distinct keys; the base path ignores every filter', () => {
    const v = fc.constantFrom('', 'a', 'b')
    fc.assert(fc.property(v, v, v, v, v, v, v, v, (t1, r1, p1, q1, t2, r2, p2, q2) => {
      const a = trailQueryPlan({ workstream: t1, repo: r1, phase: p1, q: q1, preset: 'all' })
      const b = trailQueryPlan({ workstream: t2, repo: r2, phase: p2, q: q2, preset: 'all' })
      expect(a.basePath).toBe('/trail?limit=200')
      expect(JSON.stringify(a.signalKey) === JSON.stringify(b.signalKey)).toBe(t1 === t2 && r1 === r2 && p1 === p2 && q1 === q2)
      expect(a.signalOn).toBe(!!(t1 || r1 || p1 || q1))
    }), FC)
  })
})

describe('mergeDecisionPages / withFilteredPage', () => {
  const row = (id: string, ts: string, decision = 'x') => ({ id, ts, decision, phase: 'verify' }) as TrailDecision
  const a = row('d_a', '2026-10-03T00:00:00Z'), b = row('d_b', '2026-10-02T00:00:00Z'), c = row('d_c', '2026-10-01T00:00:00Z')

  test('newest-first union by id; the first page carrying an id wins; id-less rows are dropped', () => {
    const b2 = row('d_b', '2026-10-02T00:00:00Z', 'later copy')
    const merged = mergeDecisionPages([[c, b], [b2, a, row('', '2026-10-04T00:00:00Z')]])
    expect(merged.map(d => d.id)).toEqual(['d_a', 'd_b', 'd_c'])
    expect(merged[1]).toBe(b)
    expect(mergeDecisionPages([])).toEqual([])
  })

  test('a filtered page with no new id returns the base array itself', () => {
    const base = mergeDecisionPages([[a, b]])
    expect(withFilteredPage(base, [], [[a, b], []])).toBe(base)
    expect(withFilteredPage(base, [b], [[a, b], [b]])).toBe(base)
    expect(withFilteredPage(base, [row('', '2026-10-05T00:00:00Z')], [[a, b]])).toBe(base)
  })

  test('a filtered page with a new id rebuilds the merged ledger input', () => {
    const base = mergeDecisionPages([[a, b]])
    const next = withFilteredPage(base, [b, c], [[a, b], [b, c]])
    expect(next).not.toBe(base)
    expect(next.map(d => d.id)).toEqual(['d_a', 'd_b', 'd_c'])
  })

  test('property: identity is kept exactly when every page id is already in the base', () => {
    const ids = fc.uniqueArray(fc.constantFrom('d_1', 'd_2', 'd_3', 'd_4', 'd_5'), { maxLength: 5 })
    fc.assert(fc.property(ids, ids, (baseIds, pageIds) => {
      const mk = (id: string) => row(id, `2026-10-0${id.slice(2)}T00:00:00Z`)
      const base = mergeDecisionPages([baseIds.map(mk)])
      const page = pageIds.map(mk)
      const out = withFilteredPage(base, page, [baseIds.map(mk), page])
      const covered = pageIds.every(id => baseIds.includes(id))
      expect(out === base).toBe(covered)
      expect(new Set(out.map(d => d.id))).toEqual(new Set([...baseIds, ...pageIds]))
    }), FC)
  })
})
