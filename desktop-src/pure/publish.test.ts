import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { Card, LocalTarget, LocalVerification, PublishPanel, PublishTarget, SaveError } from '../types/domain'
import { PUBLISH_ERROR_TITLES, errorDetailObject, localVerification, publishDefaults, publishDrift, publishEligibility, publishErrorText, publishRequestBody, publishedChangeId } from './publish'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1108, numRuns: 100 } as const

const SHA = '0123456789abcdef0123456789abcdef01234567'
const SHA2 = 'fedcba9876543210fedcba9876543210fedcba98'
const SHA64 = 'ab'.repeat(32)
const TARGET = { repo: 'acme/app', branch: 'feat/x', head_sha: SHA }

const lane = (id: string, phase: string, extra: Partial<Card> = {}): Card =>
  ({ id, phase, status: 'done', verdict: 'pass', local_target: { ...TARGET }, ...extra }) as Card
const DIFF = lane('d', 'verify-diff')
const BB = lane('b', 'verify-blackbox')
const NONE: LocalVerification = { verified: false, mode: 'none', label: 'not verified', reason: 'No local verification at this head yet.', lanes: [] }
const PANEL_FAIL_REASON = 'The verification panel has not reached a pass consensus.'
const STD_REASON = 'Code Check and Behavior Check must both pass at this head.'

describe('localVerification: lane selection', () => {
  test('no cards / non-array cards => none', () => {
    expect(localVerification(TARGET, [], [])).toEqual(NONE)
    expect(localVerification(TARGET, null, null)).toEqual(NONE)
    expect(localVerification(TARGET, undefined, undefined)).toEqual(NONE)
    expect(localVerification(TARGET, { 0: DIFF } as unknown as Card[], [])).toEqual(NONE)
    expect(localVerification(null as unknown as LocalTarget, [], [])).toEqual(NONE)
  })
  test('non-matching cards are ignored', () => {
    const cards: (Card | null | undefined)[] = [
      null,
      undefined,
      { id: 'n', phase: 'verify-diff' } as Card,
      lane('i', 'implement'),
      lane('v', 'verify'),
      lane('br', 'verify-diff', { local_target: { ...TARGET, branch: 'other' } }),
      lane('sh', 'verify-diff', { local_target: { ...TARGET, head_sha: SHA2 } }),
      lane('rp', 'verify-blackbox', { local_target: { ...TARGET, repo: 'acme/other' } })
    ]
    expect(localVerification(TARGET, cards, [])).toEqual(NONE)
  })
  test('sha and repo are compared trimmed and case-insensitively; missing repos match', () => {
    const d = lane('d', 'verify-diff', { local_target: { ...TARGET, head_sha: ` ${SHA.toUpperCase()} `, repo: 'ACME/App' } })
    const b = lane('b', 'verify-blackbox', { local_target: { branch: 'feat/x', head_sha: SHA } })
    const r = localVerification({ ...TARGET, head_sha: ` ${SHA.toUpperCase()}`, repo: ' Acme/APP ' }, [d, b], [])
    expect(r).toEqual<LocalVerification>({ verified: true, mode: 'standard', label: 'Code Check PASS · Behavior Check PASS', reason: '', lanes: [d, b] })
    const noRepo = localVerification({ branch: 'feat/x', head_sha: SHA }, [lane('x', 'verify-diff', { local_target: { ...TARGET, repo: 'z/z' } })], [])
    expect(noRepo.lanes.map(c => c.id)).toEqual(['x'])
  })
})

describe('localVerification: standard lanes', () => {
  test('both pass => verified, any order, uppercase verdicts', () => {
    const d = { ...DIFF, verdict: 'PASS' }
    expect(localVerification(TARGET, [BB, d], [])).toEqual<LocalVerification>({ verified: true, mode: 'standard', label: 'Code Check PASS · Behavior Check PASS', reason: '', lanes: [BB, d] })
  })
  test('missing / unfinished / extra unfinished lane => verifying', () => {
    const verifying = (lanes: Card[]): LocalVerification => ({ verified: false, mode: 'standard', label: 'verifying', reason: STD_REASON, lanes })
    expect(localVerification(TARGET, [DIFF], [])).toEqual(verifying([DIFF]))
    expect(localVerification(TARGET, [BB], [])).toEqual(verifying([BB]))
    const running = { ...BB, status: 'running' }
    expect(localVerification(TARGET, [DIFF, running], [])).toEqual(verifying([DIFF, running]))
    const noVerdict = lane('d2', 'verify-diff', { verdict: null })
    expect(localVerification(TARGET, [DIFF, BB, noVerdict], [])).toEqual(verifying([DIFF, BB, noVerdict]))
    const runningPass = lane('d3', 'verify-diff', { status: 'running' })
    expect(localVerification(TARGET, [DIFF, BB, runningPass], [])).toEqual(verifying([DIFF, BB, runningPass]))
  })
  test('reject / inconclusive lanes block with a counted reason', () => {
    const rej = { ...DIFF, verdict: 'reject' }
    expect(localVerification(TARGET, [rej, BB], [])).toEqual<LocalVerification>({ verified: false, mode: 'standard', label: 'rejected', reason: '1 verification card rejected or inconclusive at this head.', lanes: [rej, BB] })
    const inc = { ...BB, verdict: 'inconclusive', status: 'running' }
    expect(localVerification(TARGET, [rej, inc], []).reason).toBe('2 verification cards rejected or inconclusive at this head.')
    expect(localVerification(TARGET, [{ ...DIFF, verdict: 'fail' }], []).label).toBe('rejected')
  })
})

describe('localVerification: panel lanes', () => {
  const pl = lane('p', 'verify-diff', { panel_id: 'p1', verdict: 'reject' })
  test('passing panel => verified with vendor count', () => {
    const panels: PublishPanel[] = [{ id: 'p0', consensus: 'fail', lanes: [] }, { id: 'p1', consensus: 'pass', vendors: ['a', 'b'], lanes: [] }]
    expect(localVerification(TARGET, [pl], panels)).toEqual<LocalVerification>({ verified: true, mode: 'panel', label: 'Panel PASS · 2 vendors', reason: '', lanes: [pl], panelId: 'p1' })
    expect(localVerification(TARGET, [pl], [{ id: 'p1', consensus: 'pass', vendors: ['a'], lanes: [] }]).label).toBe('Panel PASS · 1 vendor')
    expect(localVerification(TARGET, [pl], [{ id: 'p1', consensus: 'pass', vendors: 'x', lanes: [1, 2, 3] }]).label).toBe('Panel PASS · 3 vendors')
  })
  test('panel id compared as string', () => {
    const numeric = lane('p', 'verify-diff', { panel_id: 7 as unknown as string })
    expect(localVerification(TARGET, [numeric], [{ id: '7', consensus: 'pass', lanes: [1] }]).verified).toBe(true)
  })
  test('non-pass / missing panel => not verified', () => {
    const fail = (label: string): LocalVerification => ({ verified: false, mode: 'panel', label, reason: PANEL_FAIL_REASON, lanes: [pl] })
    expect(localVerification(TARGET, [pl], [{ id: 'p1', consensus: 'fail', lanes: [] }])).toEqual(fail('Panel fail'))
    expect(localVerification(TARGET, [pl], [{ id: 'p1', consensus: '', lanes: [] }])).toEqual(fail('Panel pending'))
    expect(localVerification(TARGET, [pl], [{ id: 'p2', consensus: 'pass', lanes: [] }])).toEqual(fail('Panel pending'))
    expect(localVerification(TARGET, [pl], null)).toEqual(fail('Panel pending'))
    expect(localVerification(TARGET, [pl], { 0: { id: 'p1', consensus: 'pass' } } as unknown as PublishPanel[])).toEqual(fail('Panel pending'))
  })
  test('standard blockers beat panels; panel lanes never block', () => {
    const rej = { ...BB, verdict: 'block' }
    expect(localVerification(TARGET, [pl, rej], [{ id: 'p1', consensus: 'pass', lanes: [] }]).label).toBe('rejected')
  })
})

const card = (extra: Record<string, unknown> = {}): Card =>
  ({ id: 'c1', phase: 'implement', title: '[impl] Add x', local_target: { ...TARGET, base_branch: 'main', pr_title: 'T', pr_body: 'B' }, ...extra }) as Card
const FULL_TARGET: PublishTarget = { repo: 'acme/app', branch: 'feat/x', base_branch: 'main', head_sha: SHA, pr_title: 'T', pr_body: 'B' }

describe('publishEligibility', () => {
  test('gates in order: target, pr, verify card', () => {
    expect(publishEligibility(null, [], [])).toEqual({ eligible: false, reason: 'no-local-target' })
    expect(publishEligibility(undefined, [], [])).toEqual({ eligible: false, reason: 'no-local-target' })
    expect(publishEligibility(card({ local_target: null }), [], [])).toEqual({ eligible: false, reason: 'no-local-target' })
    expect(publishEligibility(card({ local_target: [] as unknown as Card['local_target'] }), [], [])).toEqual({ eligible: false, reason: 'no-local-target' })
    expect(publishEligibility(card({ pr: { url: 'https://x' } as Card['pr'], phase: 'verify-diff' }), [], [])).toEqual({ eligible: false, reason: 'has-pr' })
    expect(publishEligibility(card({ phase: 'verify-diff' }), [DIFF, BB], [])).toEqual({ eligible: false, reason: 'verify-card' })
    expect(publishEligibility(card({ phase: 'verify-blackbox' }), [DIFF, BB], [])).toEqual({ eligible: false, reason: 'verify-card' })
  })
  test('invalid targets', () => {
    const bad = (lt: Record<string, unknown>) => publishEligibility(card({ local_target: lt as Card['local_target'] }), [DIFF, BB], [])
    for (const lt of [
      { ...TARGET, branch: '' }, { ...TARGET, branch: '   ' }, { ...TARGET, branch: 'holdout-x' }, { ...TARGET, branch: 5 },
      { ...TARGET, head_sha: SHA.slice(0, 39) }, { ...TARGET, head_sha: `${SHA}0` }, { ...TARGET, head_sha: `${SHA.slice(0, 39)}g` }, { ...TARGET, head_sha: null }
    ]) expect(bad(lt)).toEqual({ eligible: false, reason: 'invalid-target' })
  })
  test('a nested GitLab repository path is a known repo', () => {
    const nested = { ...TARGET, repo: 'grp/sub/app' }
    const lanes = [DIFF, BB].map(c => ({ ...c, local_target: nested }))
    expect(publishEligibility(card({ local_target: { ...nested } }), lanes, [])).toMatchObject({ eligible: true, target: { repo: 'grp/sub/app' } })
  })
  test('unknown repo keeps the scrubbed target', () => {
    for (const repo of [null, '', 'no-slash', 'a//c', 'acme/holdout', 'a b/c']) {
      const r = publishEligibility(card({ local_target: { ...TARGET, repo, base_branch: ' ', pr_title: 'holdout', pr_body: null } as Card['local_target'] }), [], [])
      expect(r).toEqual({ eligible: false, reason: 'unknown-repo', target: { repo: null, branch: 'feat/x', base_branch: null, head_sha: SHA, pr_title: null, pr_body: null } })
    }
  })
  test('unverified vs eligible', () => {
    expect(publishEligibility(card(), [DIFF], [])).toEqual({ eligible: false, reason: 'unverified', target: FULL_TARGET, verification: localVerification(FULL_TARGET, [DIFF], []) })
    const v = localVerification(FULL_TARGET, [DIFF, BB], [])
    expect(publishEligibility(card(), [DIFF, BB], [])).toEqual({ eligible: true, reason: null, target: FULL_TARGET, verification: v })
  })
  test('sha is trimmed + lowercased; 64-hex accepted', () => {
    const up = publishEligibility(card({ local_target: { ...TARGET, head_sha: ` ${SHA.toUpperCase()} ` } }), [DIFF, BB], [])
    expect(up.eligible).toBe(true)
    expect(up.target?.head_sha).toBe(SHA)
    const lanes64 = [DIFF, BB].map(c => ({ ...c, local_target: { ...TARGET, head_sha: SHA64 } }))
    expect(publishEligibility(card({ local_target: { ...TARGET, head_sha: SHA64 } }), lanes64, []).eligible).toBe(true)
  })
  test('property: short / malformed SHA is never eligible', () => {
    const hex = fc.string({ unit: fc.constantFrom(...'0123456789abcdefg'.split('')), maxLength: 39 })
    fc.assert(fc.property(hex, sha => {
      const lanes = [DIFF, BB].map(c => ({ ...c, local_target: { ...TARGET, head_sha: sha } }))
      expect(publishEligibility(card({ local_target: { ...TARGET, head_sha: sha } }), lanes, [])).toEqual({ eligible: false, reason: 'invalid-target' })
    }), FC)
  })
  test('property: without a passing lane pair at the head, never eligible', () => {
    const arb = fc.array(fc.record({ phase: fc.constantFrom('verify-diff', 'verify-blackbox', 'implement'), verdict: fc.constantFrom('pass', 'reject', null), sha: fc.constantFrom(SHA, SHA2) }), { maxLength: 4 })
    fc.assert(fc.property(arb, specs => {
      const lanes = specs.map((s, i) => lane(`l${i}`, s.phase, { verdict: s.verdict, local_target: { ...TARGET, head_sha: s.sha } }))
      const ok = (ph: string) => specs.some(s => s.phase === ph && s.sha === SHA && s.verdict === 'pass')
      const clean = specs.every(s => s.phase === 'implement' || s.sha !== SHA || s.verdict === 'pass')
      expect(publishEligibility(card(), lanes, []).eligible).toBe(ok('verify-diff') && ok('verify-blackbox') && clean)
    }), FC)
  })
})

describe('publishDefaults', () => {
  const v = { label: 'Panel PASS · 2 vendors' } as LocalVerification
  test('target title/body win', () => {
    expect(publishDefaults(card(), FULL_TARGET, v)).toEqual({ title: 'T', body: 'B', draft: false })
  })
  test('fallbacks', () => {
    const t = { ...FULL_TARGET, pr_title: null, pr_body: null }
    expect(publishDefaults(card(), t, v)).toEqual({ title: 'Add x', body: `Verified locally: Panel PASS · 2 vendors at ${SHA.slice(0, 12)}.`, draft: false })
    expect(publishDefaults(null, t, null)).toEqual({ title: 'feat/x', body: `Verified locally: local verification passed at ${SHA.slice(0, 12)}.`, draft: false })
    expect(publishDefaults(card({ title: '[x]' }), t, { label: '' } as LocalVerification).title).toBe('feat/x')
    expect(publishDefaults(card({ title: '[x]' }), t, { label: '' } as LocalVerification).body).toBe(`Verified locally: local verification passed at ${SHA.slice(0, 12)}.`)
  })
})

describe('publishRequestBody', () => {
  const t: PublishTarget = { ...FULL_TARGET, base_branch: null }
  test('minimal body', () => {
    expect(publishRequestBody(t, null, null)).toStrictEqual({ repo: 'acme/app', branch: 'feat/x', expected_head_sha: SHA, title: '', draft: false, confirmed: true })
    expect(publishRequestBody(t, { body: '   ', title: null }, { id: '', workstream: '-bad' } as Card)).toStrictEqual({ repo: 'acme/app', branch: 'feat/x', expected_head_sha: SHA, title: '', draft: false, confirmed: true })
    expect(publishRequestBody(t, {}, { id: 5, workstream: 5 } as unknown as Card)).toStrictEqual({ repo: 'acme/app', branch: 'feat/x', expected_head_sha: SHA, title: '', draft: false, confirmed: true })
  })
  test('full body', () => {
    expect(publishRequestBody(FULL_TARGET, { title: '  Hi  ', body: ' text \n', draft: 1 }, { id: 'c1', workstream: 'acme' } as Card)).toStrictEqual({
      repo: 'acme/app', branch: 'feat/x', expected_head_sha: SHA, title: 'Hi', draft: true, confirmed: true, body: 'text', base_branch: 'main', workstream: 'acme', card_id: 'c1'
    })
    expect(publishRequestBody(t, { title: 0, body: 0 }, null)).toStrictEqual({ repo: 'acme/app', branch: 'feat/x', expected_head_sha: SHA, title: '0', draft: false, confirmed: true, body: '0' })
  })
  test('property: always confirmed against the exact verified target', () => {
    fc.assert(fc.property(fc.record({ title: fc.anything(), body: fc.string(), draft: fc.anything() }), form => {
      const b = publishRequestBody(FULL_TARGET, form, null)
      expect([b.confirmed, b.expected_head_sha, b.branch, b.repo, b.draft]).toEqual([true, SHA, 'feat/x', 'acme/app', !!form.draft])
    }), FC)
  })
})

describe('publishErrorText', () => {
  test('exact messages', () => {
    expect(PUBLISH_ERROR_TITLES).toEqual({ 404: 'Repository not registered', 409: 'Publish refused', 422: 'Request rejected', 502: 'Push failed' })
    expect(publishErrorText({ status: 409, detail: 'd' }, 'abc')).toBe('Nothing was pushed: abc is no longer the verified head, or its verification changed. Re-verify before publishing.')
    expect(publishErrorText({ status: 502, detail: 'd' }, 'abc')).toBe('Push or change readback failed. Retry is safe; no duplicate change is created.')
    expect(publishErrorText({ status: 404, detail: 'nope' }, 'abc')).toBe('nope')
    for (const e of [null, undefined, { status: null, detail: 'x' }, { status: 0, detail: 'x' }] as (SaveError | null | undefined)[]) expect(publishErrorText(e, 'abc')).toBe('Network error. Nothing was pushed.')
  })
})

describe('errorDetailObject', () => {
  test('structured fields with precedence', () => {
    expect(errorDetailObject({ detail: { a: 1 }, body: { b: 1 } })).toEqual({ a: 1 })
    expect(errorDetailObject({ body: { b: 1 }, data: { c: 1 } })).toEqual({ b: 1 })
    expect(errorDetailObject({ data: { c: 1 }, response: { data: { d: 1 } } })).toEqual({ c: 1 })
    expect(errorDetailObject({ response: { data: { d: 1 } } })).toEqual({ d: 1 })
    expect(errorDetailObject({ detail: ' {"a":1} ' })).toEqual({ a: 1 })
    expect(errorDetailObject({ detail: '[1]' })).toBeNull()
    expect(errorDetailObject({ detail: 'nope' })).toBeNull()
    expect(errorDetailObject({ detail: [{ a: 1 }] })).toBeNull()
  })
  test('nested detail unwrapped up to 3 levels', () => {
    expect(errorDetailObject({ detail: { detail: { detail: { detail: { x: 1 } } } } })).toEqual({ x: 1 })
    expect(errorDetailObject({ detail: { detail: { detail: { detail: { detail: { x: 1 } } } } } })).toEqual({ detail: { x: 1 } })
    expect(errorDetailObject({ detail: { detail: 'str', y: 2 } })).toEqual({ detail: 'str', y: 2 })
  })
  test('message fallback', () => {
    expect(errorDetailObject({ message: 'Error: 409: {"a":1}' })).toEqual({ a: 1 })
    expect(errorDetailObject({ message: '409:{"a":\n1}' })).toEqual({ a: 1 })
    expect(errorDetailObject({ message: '1409: {"a":1}' })).toBeNull()
    expect(errorDetailObject({ message: 'x 600: {"a":1}' })).toBeNull()
    expect(errorDetailObject({ message: 'x 099: {"a":1}' })).toBeNull()
    expect(errorDetailObject({ message: '500 {"a":1}' })).toBeNull()
    expect(errorDetailObject({ message: '500: {"detail":{"k":"v"}}' })).toEqual({ k: 'v' })
    for (const e of [null, undefined, 'boom', 42, {}, { message: '' }]) expect(errorDetailObject(e)).toBeNull()
  })
})

describe('publishDrift', () => {
  test('null / empty', () => {
    expect(publishDrift(null, SHA)).toBeNull()
    expect(publishDrift(undefined, SHA)).toBeNull()
    expect(publishDrift({}, SHA)).toBeNull()
    expect(publishDrift({ head_sha: SHA.toUpperCase(), error: ' ' }, SHA)).toBeNull()
  })
  test('observed head drift', () => {
    expect(publishDrift({ head_sha: SHA2 }, SHA)).toEqual({ expected: SHA, observed: SHA2, message: null })
    expect(publishDrift({ head_sha: SHA2 }, null)).toEqual({ expected: null, observed: SHA2, message: null })
    expect(publishDrift({ head_sha: 'abcdef1', expected_head_sha: 'ABCDEF1' }, SHA)).toBeNull()
    expect(publishDrift({ head_sha: SHA2, expected_head_sha: 'abcdef1' }, SHA)).toEqual({ expected: 'abcdef1', observed: SHA2, message: null })
    expect(publishDrift({ head_sha: SHA2, expected_head_sha: 'abcdef' }, SHA)).toEqual({ expected: SHA, observed: SHA2, message: null })
    expect(publishDrift({ head_sha: SHA2, expected_head_sha: SHA2 }, SHA)).toBeNull()
    expect(publishDrift({ head_sha: 'abcdef' }, SHA)).toBeNull()
    expect(publishDrift({ head_sha: `${SHA2}0` }, SHA)).toBeNull()
  })
  test('scrubbed message', () => {
    expect(publishDrift({ error: 'moved', message: 'm' }, SHA)).toEqual({ expected: SHA, observed: null, message: 'moved' })
    expect(publishDrift({ error: 'holdout x', message: 'm' }, SHA)).toEqual({ expected: SHA, observed: null, message: 'm' })
    expect(publishDrift({ error: 'holdout x', message: 'HOLDOUT' }, SHA)).toBeNull()
  })
  test('property: observed is never the verified head', () => {
    const hex = fc.string({ unit: fc.constantFrom(...'0123456789abcdefABCDEF'.split('')), minLength: 7, maxLength: 40 })
    fc.assert(fc.property(hex, hex, (a, b) => {
      const d = publishDrift({ head_sha: a }, b)
      expect(d).toEqual(a.toLowerCase() === b.toLowerCase() ? null : { expected: b, observed: a, message: null })
    }), FC)
  })
})

describe('publishedChangeId', () => {
  test('a finite positive number or a barrier-safe non-blank string; anything else is withheld', () => {
    expect([47, 0.5, '12', 'feat/x'].map(publishedChangeId)).toEqual(['47', '0.5', '12', 'feat/x'])
    for (const bad of [0, -1, Number.NaN, Infinity, '', '  ', 'holdout/case', 'x hold-out y', { toString: null }, [1], true, null, undefined]) expect(publishedChangeId(bad)).toBeNull()
  })
})
