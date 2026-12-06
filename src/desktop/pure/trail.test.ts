import { afterEach, describe, expect, setSystemTime, test } from 'bun:test'
import fc from 'fast-check'
import type { AuditSummary, Card, Evidence, LooseDecisionDraft, TrailDecision, TrailFold } from '../types/domain'
import { forgeLinks, forgeLinksBySlug } from './forge'
import { fmtTrailClock } from './formatters'
import {
  OPTIONAL_DECISION_FIELDS, ROW_TONE, buildSupersessionChains, canonicalDecision, classifyDecisionLookupError, decisionDraftFor, decisionMatchesQuery, designApprovalState, evidencePills,
  foldRoutineDecisions, foldText, formatDecisionCountMeta, groupTrailRows, humanDecision, humanDecisionBody, isAttentionDecision,
  isRoutineDecision, isUnknownIdempotencyKeyError, resultTone, scanEvidence, summarizeTrailAudit, trailDecisions, trailFilterPredicate, trailForgeLinks, trailPath,
  trailImportance, trailWorkstreamCounts, trailWsLabel, validateDecisionDraft
} from './trail'
import { isUnitMerged } from './workstreams'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1110, numRuns: 100 } as const

// A registered repository's forge link base (`GET /repos` forge + web url).
const links = (repo: string, forge = 'github') => forgeLinks({ forge, repo, url: `https://${forge}.com/${repo}` })
const dec = (id: string, extra: Partial<TrailDecision> = {}): TrailDecision => ({ id, ...extra })
const ev = (decision: string, evidence: Evidence): TrailDecision => ({ id: 'd', decision, evidence })
// Local-time ISO timestamps (Nov 2026), so day keys and clocks are timezone-robust.
const at = (day: number, h: number, m: number) => new Date(2026, 10, day, h, m).toISOString()
const shortDay = (day: number) => new Date(2026, 10, day).toLocaleDateString([], { month: 'short', day: 'numeric' })

describe('resultTone / ROW_TONE', () => {
  test('maps known results case-insensitively, everything else to null', () => {
    expect(resultTone('PASS')).toBe('ok')
    expect(resultTone('fail')).toBe('bad')
    expect(resultTone('pending')).toBe('warn')
    expect(resultTone('spawned')).toBe('info')
    expect(resultTone(' pass')).toBeNull()
    expect(resultTone('')).toBeNull()
    expect(resultTone(null)).toBeNull()
    expect(resultTone(undefined)).toBeNull()
    expect(resultTone('nope')).toBeNull()
    expect(ROW_TONE('merged')).toBe('ok')
    expect(ROW_TONE('nope')).toBeUndefined()
    expect(ROW_TONE(null)).toBeUndefined()
  })
})

describe('humanDecision', () => {
  test('known titles, humanized fallbacks and PR casing', () => {
    expect(humanDecision('change_gate')).toBe('Change gate check')
    expect(humanDecision('mechanical_verify')).toBe('Automated checks')
    expect(humanDecision('deterministic_verify')).toBe('Automated checks')
    expect(humanDecision('implement_spawn')).toBe('Implement spawn')
    expect(humanDecision('pr_merged')).toBe('PR merged')
    expect(humanDecision('open_pr_now')).toBe('Open PR now')
    expect(humanDecision('Pr_x')).toBe('PR x')
    expect(humanDecision('xpr_prx')).toBe('Xpr prx')
    expect(humanDecision('_foo_bar_')).toBe('Foo bar')
    expect(humanDecision('toString')).toBe('ToString')
    expect(humanDecision('é_x')).toBe('É x')
    expect(humanDecision('')).toBe('')
    expect(humanDecision(null)).toBe('')
    expect(humanDecision(undefined)).toBe('')
    expect(humanDecision(0)).toBe('')
  })
  test('every Decision History title', () => {
    const titles: [string, string][] = [
      ['change_gate', 'Change gate check'], ['bootstrap_verify', 'Bootstrap verify'], ['land_change', 'Change landed'], ['publish_change', 'Publish change'],
      ['start_workstream', 'Start workstream'], ['approve_design', 'Design approved'], ['request_design_revision', 'Design revision requested'],
      ['verify_code_verdict', 'Code check verdict'], ['verify_behavior_verdict', 'Behavior check verdict'], ['verify_diff_verdict', 'Code check verdict'], ['verify_blackbox_verdict', 'Behavior check verdict'],
      ['verify_panel_consensus', 'Panel consensus'], ['escape_detected', 'Escape detected'], ['harness_audit', 'Harness audit'], ['spawn_verify', 'Spawn verification'],
      ['spawn_build', 'Spawn build'], ['spawn_implement', 'Spawn build'],
      ['arena_synthesis', 'Arena synthesis'], ['gate_policy_change', 'Gate policy change'], ['override_gate', 'Human gate override'],
      ['close_change', 'Change closed'], ['restack_change', 'Change restacked'], ['archive_workstream', 'Workstream archived'], ['mechanical_verify', 'Automated checks'],
      // historical read-only pre-rename codes
      ['pr_gate', 'Change gate check'], ['merge_pr', 'Change landed'], ['publish_pr', 'Publish change'], ['restack_pr', 'Change restacked'], ['close_pr', 'Change closed']
    ]
    for (const [code, title] of titles) expect(humanDecision(code)).toBe(title)
  })
  test('property: humanized codes contain no underscore and no edge whitespace', () => {
    fc.assert(fc.property(fc.stringMatching(/^[a-z_]{0,12}$/), code => {
      const s = humanDecision(code)
      expect(s.includes('_')).toBe(false)
      expect(s).toBe(s.trim())
    }), FC)
  })
})

describe('trailDecisions', () => {
  test('keeps id rows, newest first, stable on ties, unparsable ts as epoch', () => {
    const a = dec('a', { ts: '2026-01-01T00:00:00Z' })
    const b = dec('b', { ts: '2026-01-02T00:00:00Z' })
    const c = dec('c')
    const d = dec('d', { ts: '2026-01-02T00:00:00.123456Z' })
    const e = dec('e', { ts: '2026-01-02T00:00:00Z' })
    const old = dec('o', { ts: '1960-01-01T00:00:00Z' })
    const out = trailDecisions({ decisions: [a, b, c, null, 5, { id: '' }, { id: 0 }, { id: 7 }, { id: { x: 'd_obj' } }, 'x', old, d, e] })
    expect(out.map(x => x.id)).toEqual(['d', 'b', 'e', 'a', 'c', 'o'])
    expect(out[0]).toBe(d)
    const ties = ['t1', 't2', 't3', 't4', 't5'].map(id => dec(id, { ts: '2026-01-01T00:00:00Z' }))
    expect(trailDecisions({ decisions: ties }).map(x => x.id)).toEqual(['t1', 't2', 't3', 't4', 't5'])
    expect(trailDecisions({ decisions: [Object.assign(() => 0, { id: 'f' }), 'id'] })).toEqual([])
  })
  test('non-payloads read as empty', () => {
    expect(trailDecisions(null)).toEqual([])
    expect(trailDecisions({ decisions: 'x' })).toEqual([])
    expect(trailDecisions({})).toEqual([])
  })
})

describe('trailForgeLinks', () => {
  test('only a registered remote-forge repository (by slug or path) links; never a literal slug', () => {
    const m = forgeLinksBySlug([{ slug: 'acme-api', forge: 'gitlab', repo: 'acme/api', url: 'https://gitlab.com/acme/api' }])
    expect(trailForgeLinks('ACME-API', m)?.base).toBe('https://gitlab.com/acme/api')
    expect(trailForgeLinks('acme/api', m)?.forge).toBe('gitlab')
    expect(trailForgeLinks('o/r', m)).toBeNull()
    expect(trailForgeLinks('o/r', null)).toBeNull()
    expect(trailForgeLinks(null, undefined)).toBeNull()
  })
})

describe('evidencePills: delivery and signals', () => {
  test('PR, head, branch -> base and draft in order', () => {
    const d = ev('land_change', { change_id: 12, head_sha: 'abcdef0123', branch: 'feat', base_branch: 'main', draft: true })
    expect(evidencePills(d, links('acme/api'))).toEqual([
      { key: 'change_id', text: 'PR #12', href: 'https://github.com/acme/api/pull/12', title: 'Open acme/api#12' },
      { key: 'head_sha', text: 'abcdef0', title: 'head_sha abcdef0123' },
      { key: 'branch', label: 'branch', text: 'feat → main', title: 'branch feat → base main' },
      { key: 'draft', text: 'draft', title: 'draft true' }
    ])
    expect(evidencePills(d, null)[0]).toEqual({ key: 'change_id', text: 'Change #12', href: null, title: 'change_id 12' })
  })
  test('PR links need a positive safe integer and a repo', () => {
    for (const n of [0, -3, 1.5, 'abc', 2 ** 60]) {
      const p = evidencePills(ev('x', { pr_number: n }), links('a/b'))
      expect(p).toEqual([{ key: 'pr_number', text: `PR #${n}`, href: null, title: `pr_number ${n}` }])
    }
    expect(evidencePills(ev('x', { pr_number: 4 }), null)[0]?.href).toBeNull()
    expect(evidencePills(ev('x', { pr_number: '7' }), links('a/b'))[0]?.href).toBe('https://github.com/a/b/pull/7')
    expect(evidencePills(ev('x', { pr_number: 1 }), links('a/b'))[0]?.href).toBe('https://github.com/a/b/pull/1')
    expect(evidencePills(ev('x', { pr_number: '' }), links('a/b'))).toEqual([])
    expect(evidencePills(ev('x', { pr_number: null }), links('a/b'))).toEqual([])
  })
  test('canonical change_id: forge-labelled link, nested GitLab path, local branch as plain text', () => {
    const gl = links('grp/sub/app', 'gitlab')
    expect(evidencePills(ev('land_change', { change_id: 5, pr_number: 9 }), gl)).toEqual([
      { key: 'change_id', text: 'MR !5', href: 'https://gitlab.com/grp/sub/app/-/merge_requests/5', title: 'Open grp/sub/app#5' }
    ])
    expect(evidencePills(ev('land_change', { change_id: 'feat/x', base_branch: 'main' }), links('a/b'))).toEqual([
      { key: 'change_id', label: 'branch', text: 'feat/x', title: 'change_id feat/x' },
      { key: 'base_branch', label: 'base branch', text: 'main', title: 'base_branch main' }
    ])
    expect(evidencePills(ev('land_change', { change_id: '6' }), links('a/b'))[0]).toEqual({ key: 'change_id', text: 'PR #6', href: 'https://github.com/a/b/pull/6', title: 'Open a/b#6' })
    expect(evidencePills(ev('land_change', { change_id: 'c'.repeat(60) }), null)[0]?.text).toBe('c'.repeat(48))
    expect(evidencePills(ev('land_change', { change_id: 7 }), null)[0]).toEqual({ key: 'change_id', text: 'Change #7', href: null, title: 'change_id 7' })
    for (const branch of ['feat/12', '12abc', '1-2']) expect(evidencePills(ev('land_change', { change_id: branch }), links('a/b'))[0]).toMatchObject({ label: 'branch', text: branch })
    expect(evidencePills(ev('land_change', { change_id: '123' }), links('a/b'))[0]?.href).toBe('https://github.com/a/b/pull/123')
    expect(evidencePills(ev('land_change', { change_id: 7.5 }), null)[0]).toEqual({ key: 'change_id', text: 'Change #7.5', href: null, title: 'change_id 7.5' })
  })

  test('change ids narrow to a finite number or non-blank string; objects and booleans never render or throw', () => {
    for (const bad of [true, { toString: null }, { a: 1 }, [3], NaN, Infinity, '  ']) expect(evidencePills(ev('land_change', { change_id: bad }), links('a/b'))).toEqual([])
    expect(evidencePills(ev('land_change', { change_id: { toString: null }, pr_number: 9 }), links('a/b'))).toEqual([
      { key: 'pr_number', text: 'PR #9', href: 'https://github.com/a/b/pull/9', title: 'Open a/b#9' }
    ])
    expect(evidencePills(ev('land_change', { pr_number: { toString: null } }), null)).toEqual([])
  })
  test('branch variants', () => {
    const long = 'b'.repeat(60)
    expect(evidencePills(ev('x', { branch: long }), null)).toEqual([{ key: 'branch', label: 'branch', text: 'b'.repeat(48), title: `branch ${long}` }])
    expect(evidencePills(ev('x', { branch: { a: 1 }, base_branch: 'm'.repeat(40) }), null)).toEqual([{ key: 'base_branch', label: 'base branch', text: 'm'.repeat(32), title: `base_branch ${'m'.repeat(40)}` }])
    expect(evidencePills(ev('x', { branch: 'f', base_branch: '' }), null)).toEqual([{ key: 'branch', label: 'branch', text: 'f', title: 'branch f' }])
    expect(evidencePills(ev('x', { branch: 'f', base_branch: ['x'] }), null)).toEqual([{ key: 'branch', label: 'branch', text: 'f', title: 'branch f' }])
    expect(evidencePills(ev('x', { draft: 'true', head_sha: '' }), null)).toEqual([])
  })
  test('signal pills', () => {
    const d = ev('x', { patch_id: 'abcdef123', tests_passed: 5, tests_failed: 2, escaped_from: 'verify', side_effect_age_s: 125, worker_pid: 42, card_id: 't_1' })
    expect(evidencePills(d, null)).toEqual([
      { key: 'patch_id', label: 'patch-id', text: 'abcdef1', title: 'patch_id abcdef123' },
      { key: 'tests_passed', text: '5 pass', tone: 'ok', title: 'tests_passed 5' },
      { key: 'tests_failed', text: '2 fail', tone: 'bad', title: 'tests_failed 2' },
      { key: 'escaped_from', label: 'escaped from', text: 'verify', title: 'escaped_from verify' },
      { key: 'side_effect_age_s', label: 'idle', text: '2m', tone: 'bad', title: 'side_effect_age_s 125' },
      { key: 'worker_pid', label: 'pid', text: '42', title: 'worker_pid 42' },
      { key: 'card_id', text: 't_1', title: 'card_id t_1' }
    ])
    expect(evidencePills(ev('x', { tests_failed: 0 }), null)).toEqual([])
    expect(evidencePills(ev('x', { tests_failed: '0' }), null)).toEqual([])
    expect(evidencePills(ev('x', { tests_passed: 0 }), null)).toEqual([{ key: 'tests_passed', text: '0 pass', tone: 'ok', title: 'tests_passed 0' }])
    const empties = { patch_id: '', tests_passed: '', tests_failed: '', escaped_from: '', side_effect_age_s: '', worker_pid: '', card_id: '' }
    expect(evidencePills(ev('x', empties), null)).toEqual([])
    const nulls = { patch_id: null, tests_passed: null, tests_failed: null, escaped_from: null, side_effect_age_s: null, worker_pid: null, card_id: null }
    expect(evidencePills(ev('x', nulls), null)).toEqual([])
  })
  test('other scalar keys follow; objects, empties and holdout are dropped', () => {
    const d = ev('x', { foo_bar_baz: 'y'.repeat(40), n: 0, f: false, nul: null, e: '', o: { a: 1 }, arr: [1], holdout_x: 1, note: 'see HOLDOUT', kind: 'k' })
    expect(evidencePills(d, null)).toEqual([
      { key: 'foo_bar_baz', label: 'foo bar baz', text: 'y'.repeat(32), title: `foo_bar_baz ${'y'.repeat(40)}` },
      { key: 'n', label: 'n', text: '0', title: 'n 0' },
      { key: 'f', label: 'f', text: 'false', title: 'f false' },
      { key: 'kind', label: 'kind', text: 'k', title: 'kind k' }
    ])
  })
  test('missing or non-object evidence reads as empty', () => {
    expect(evidencePills(null, links('a/b'))).toEqual([])
    expect(evidencePills(dec('x'), links('a/b'))).toEqual([])
    expect(evidencePills(dec('x', { evidence: [{ pr_number: 1 }] as unknown as Evidence }), links('a/b'))).toEqual([])
    expect(evidencePills(dec('x', { evidence: 'pr' as unknown as Evidence }), links('a/b'))).toEqual([])
  })
})

describe('evidencePills: start_workstream and arena', () => {
  test('start_workstream mode and read-only', () => {
    expect(evidencePills(ev('start_workstream', { kind: 'g'.repeat(40), read_only: true, extra: 'z' }), null)).toEqual([
      { key: 'kind', title: `kind ${'g'.repeat(40)}`, label: 'mode', text: 'g'.repeat(32), tone: 'info' },
      { key: 'read_only', title: 'read_only true', text: 'read-only', tone: 'warn' },
      { key: 'extra', label: 'extra', text: 'z', title: 'extra z' }
    ])
    expect(evidencePills(ev('start_workstream', { kind: 5, read_only: 'true' }), null)).toEqual([])
    expect(evidencePills(ev('start_workstream', { kind: '', read_only: false }), null)).toEqual([])
    expect(evidencePills(ev('land_change', { read_only: true }), null)).toEqual([{ key: 'read_only', label: 'read only', text: 'true', title: 'read_only true' }])
  })
  test('arena pills', () => {
    const d = ev('arena_synthesis', { arena_id: 'a'.repeat(40), target: 'design', candidates: [{ vendor: 'claude' }, { vendor: 'gpt' }], judge_vendor: 'opus', extra: 1 })
    expect(evidencePills(d, null)).toEqual([
      { key: 'arena_id', title: `arena_id ${'a'.repeat(40)}`, label: 'arena', text: 'a'.repeat(32) },
      { key: 'target', title: 'target design', label: 'target', text: 'design' },
      { key: 'candidates', title: 'candidates claude, gpt', label: 'candidates', text: 'claude · gpt' },
      { key: 'judge_vendor', title: 'judge_vendor opus', label: 'judge', text: 'opus' },
      { key: 'extra', label: 'extra', text: '1', title: 'extra 1' }
    ])
  })
  test('arena detection by code or arena_id', () => {
    expect(evidencePills(ev('spawn_arena', { judge_vendor: 'j' }), null)).toEqual([{ key: 'judge_vendor', title: 'judge_vendor j', label: 'judge', text: 'j' }])
    expect(evidencePills(ev('arena', { judge_vendor: 'j' }), null)[0]?.label).toBe('judge')
    expect(evidencePills(ev('arena_x', { judge_vendor: 'j' }), null)[0]?.label).toBe('judge')
    expect(evidencePills(ev('arenas_x', { judge_vendor: 'j' }), null)).toEqual([{ key: 'judge_vendor', label: 'judge vendor', text: 'j', title: 'judge_vendor j' }])
    expect(evidencePills(ev('xarena', { judge_vendor: 'j' }), null)[0]?.label).toBe('judge vendor')
    expect(evidencePills(ev('other', { arena_id: 0 }), null)).toEqual([{ key: 'arena_id', title: 'arena_id 0', label: 'arena', text: '0' }])
    expect(evidencePills(ev('other', { arena_id: '', judge_vendor: 'j' }), null)[0]?.label).toBe('judge vendor')
    expect(evidencePills(ev('other', { arena_id: { a: 1 }, target: 't' }), null)).toEqual([{ key: 'target', title: 'target t', label: 'target', text: 't' }])
    expect(evidencePills(ev('arena', { target: { a: 1 }, judge_vendor: ['x'] }), null)).toEqual([])
  })
  test('arena candidates text', () => {
    const cand = (candidates: Evidence[string]) => evidencePills(ev('arena', { candidates }), null)
    expect(cand(['a', 'b', 'c'])).toEqual([{ key: 'candidates', title: 'candidates a, b, c', label: 'candidates', text: 'a · b · c' }])
    expect(cand(['a', 'b', 'c', 'd'])).toEqual([{ key: 'candidates', title: 'candidates a, b, c, d', label: 'candidates', text: '4' }])
    expect(cand([{ vendor: 'a' }, {}])).toEqual([{ key: 'candidates', title: 'candidates a', label: 'candidates', text: '2' }])
    expect(cand([{}])).toEqual([{ key: 'candidates', title: 'candidates 1', label: 'candidates', text: '1' }])
    expect(cand([{ vendor: '' }, null, 3])).toEqual([{ key: 'candidates', title: 'candidates 3', label: 'candidates', text: '3' }])
    expect(cand(['v'.repeat(40)])).toEqual([{ key: 'candidates', title: `candidates ${'v'.repeat(40)}`, label: 'candidates', text: 'v'.repeat(32) }])
    expect(cand([{ vendor: 5 }])).toEqual([{ key: 'candidates', title: 'candidates 1', label: 'candidates', text: '1' }])
    expect(cand([])).toEqual([])
    expect(cand('abc')).toEqual([{ key: 'candidates', label: 'candidates', text: 'abc', title: 'candidates abc' }])
  })
})

describe('evidencePills: issue intake', () => {
  test('issue link only from the registered forge (never the evidence repo), verdict, flags and counts', () => {
    const d = ev('issue_intake', { issue_number: 7, verdict: 'verified_fix', stop_the_line: true, actionable: ['a', '', null, 'b'], issue_numbers: [1, 2, null], repo: 'o/r' })
    expect(evidencePills(d, null)).toEqual([
      { key: 'issue_number', label: 'issue', text: '#7', title: 'issue_number 7' },
      { key: 'verdict', title: 'verdict verified_fix', label: 'verdict', text: 'verified_fix', tone: 'ok' },
      { key: 'stop_the_line', title: 'stop_the_line true', text: 'stop the line', tone: 'bad' },
      { key: 'actionable', title: 'actionable a, , , b', text: 'actionable 2', tone: 'info' },
      { key: 'issue_numbers', title: 'issues 2', label: 'issues', text: '2' },
      { key: 'repo', label: 'repo', text: 'o/r', title: 'repo o/r' }
    ])
    expect(evidencePills(d, links('g/h'))[0]).toEqual({ key: 'issue_number', text: '#7', href: 'https://github.com/g/h/issues/7', title: 'Open g/h issue #7' })
    expect(evidencePills(d, links('g/sub/h', 'gitlab'))[0]?.href).toBe('https://gitlab.com/g/sub/h/-/issues/7')
  })
  test('unlinkable issue, bad verdict and summed counts', () => {
    const d = ev('issue_intake_triage', { issue_number: 'abc', verdict: 'fix_incomplete', counts: { a: 2, b: 3, c: -1, d: 1.5, e: '4' } })
    expect(evidencePills(d, links('g/h'))).toEqual([
      { key: 'issue_number', title: 'issue_number abc', label: 'issue', text: '#abc' },
      { key: 'verdict', title: 'verdict fix_incomplete', label: 'verdict', text: 'fix_incomplete', tone: 'bad' },
      { key: 'issue_numbers', title: 'issues 5', label: 'issues', text: '5' }
    ])
    expect(evidencePills(ev('issue_intake', { issue_number: 0 }), links('g/h'))).toEqual([{ key: 'issue_number', title: 'issue_number 0', label: 'issue', text: '#0' }])
    expect(evidencePills(ev('issue_intake', { issue_number: 'x'.repeat(40), repo: 'bad' }), null)[0]).toEqual({ key: 'issue_number', title: `issue_number ${'x'.repeat(40)}`, label: 'issue', text: `#${'x'.repeat(32)}` })
    expect(evidencePills(ev('issue_intake', { issue_number: 3, repo: 5 }), null)[0]).toEqual({ key: 'issue_number', title: 'issue_number 3', label: 'issue', text: '#3' })
  })
  test('neutral verdict, empty issue list, false flags', () => {
    expect(evidencePills(ev('issue_intake', { verdict: 'maybe', issue_numbers: [], stop_the_line: false, actionable: [] }), null)).toEqual([
      { key: 'verdict', title: 'verdict maybe', label: 'verdict', text: 'maybe' },
      { key: 'issue_numbers', title: 'issues 0', label: 'issues', text: '0' }
    ])
    expect(evidencePills(ev('issue_intake', { issue_numbers: 3, verdict: { a: 1 }, issue_number: '' }), null)).toEqual([{ key: 'issue_numbers', title: 'issues 3', label: 'issues', text: '3' }])
    expect(evidencePills(ev('issue_intake', { issue_numbers: 1.5, counts: { a: 1 } }), null)).toEqual([{ key: 'issue_numbers', title: 'issues 1', label: 'issues', text: '1' }])
    expect(evidencePills(ev('issue_intake', { issue_numbers: -2 }), null)).toEqual([{ key: 'issue_numbers', title: 'issues 0', label: 'issues', text: '0' }])
    expect(evidencePills(ev('issue_intake', { counts: [1, 2] }), null)).toEqual([])
    expect(evidencePills(ev('issue_intake', { counts: 5 }), null)).toEqual([])
    expect(evidencePills(ev('issue_intake', { issue_numbers: '5' }), null)).toEqual([{ key: 'issue_numbers', title: 'issues 0', label: 'issues', text: '0' }])
    expect(evidencePills(ev('issue_intake', { issue_number: 3, repo: ['o/r'] }), null)[0]).toEqual({ key: 'issue_number', title: 'issue_number 3', label: 'issue', text: '#3' })
    expect(evidencePills(ev('x_issue_intake', { issue_number: 3 }), null)).toEqual([{ key: 'issue_number', label: 'issue number', text: '3', title: 'issue_number 3' }])
    expect(evidencePills(ev('issue_intake', { counts: { a: 0 }, actionable: 'yes' }), null)).toEqual([])
    expect(evidencePills(ev('x_issue_intake', { verdict: 'v' }), null)).toEqual([{ key: 'verdict', label: 'verdict', text: 'v', title: 'verdict v' }])
  })
})

describe('evidencePills: skill eval', () => {
  test('winner label, disqualified, phase and decider', () => {
    const d = ev('skill_eval', { verdict: 'decided', winner: 'b', winner_label: 'B', disqualified: ['x', { k: 1 }, '', 'y'], eval_phase: 'final', decided_by: 'judge', z: '1' })
    expect(evidencePills(d, null)).toEqual([
      { key: 'winner_label', title: 'winner_label B', label: 'winner', text: 'B', tone: 'ok' },
      { key: 'disqualified', title: 'disqualified x, [object Object], , y', label: 'disqualified', text: 'x, y', tone: 'bad' },
      { key: 'eval_phase', title: 'eval_phase final', label: 'eval phase', text: 'final' },
      { key: 'decided_by', title: 'decided_by judge', label: 'decided by', text: 'judge' },
      { key: 'z', label: 'z', text: '1', title: 'z 1' }
    ])
  })
  test('tie, none, scalar disqualified and object winners', () => {
    expect(evidencePills(ev('skill_eval', { winner: 'tie', disqualified: 'z' }), null)).toEqual([
      { key: 'winner', title: 'winner tie', label: 'winner', text: 'tie', tone: 'warn' },
      { key: 'disqualified', title: 'disqualified z', label: 'disqualified', text: 'z', tone: 'bad' }
    ])
    expect(evidencePills(ev('skill_eval', { winner: 'none', disqualified: false, verdict: 'v', winner_label: '' }), null)).toEqual([])
    expect(evidencePills(ev('skill_eval', { winner_label: '', winner: 'w', disqualified: true }), null)).toEqual([
      { key: 'winner', title: 'winner w', label: 'winner', text: 'w', tone: 'ok' },
      { key: 'disqualified', title: 'disqualified true', label: 'disqualified', text: 'true', tone: 'bad' }
    ])
    expect(evidencePills(ev('skill_eval', {}), null)).toEqual([])
    expect(evidencePills(ev('skill_eval', { winner: '' }), null)).toEqual([])
    expect(evidencePills(ev('skill_eval', { winner: null, winner_label: null }), null)).toEqual([])
    expect(evidencePills(ev('skill_eval', { winner: { a: 1 }, disqualified: [], eval_phase: '', decided_by: { a: 1 } }), null)).toEqual([])
    expect(evidencePills(ev('skill_eval', { winner: 0, disqualified: [{ a: 1 }, ''] }), null)).toEqual([{ key: 'winner', title: 'winner 0', label: 'winner', text: '0', tone: 'ok' }])
    expect(evidencePills(ev('skill_eval', { winner_label: 'L'.repeat(40), disqualified: 'q'.repeat(40) }), null).map(p => p.text)).toEqual(['L'.repeat(32), 'q'.repeat(32)])
    expect(evidencePills(ev('skill_evalx', { winner: 'w' }), null)).toEqual([{ key: 'winner', label: 'winner', text: 'w', title: 'winner w' }])
  })
})

describe('evidencePills: automated checks', () => {
  const full: Evidence = { pr_number: 9, mechanical_checks: 'pass', formal_spec: { status: 'fail' }, ci_gate: { status: 'pending', policy: 'auto' }, blackbox_mode: 'mechanical_only', head_sha: '0123456789', extra: 'x' }
  test('fixed order: target, Harness, Formal, CI, Fast-path, Commit', () => {
    expect(evidencePills(ev('mechanical_verify', full), links('a/b'))).toEqual([
      { key: 'pr_number', text: 'PR #9', href: 'https://github.com/a/b/pull/9', title: 'Open a/b#9' },
      { key: 'harness', label: 'Harness', text: 'pass', tone: 'ok', title: 'Harness pass' },
      { key: 'formal', label: 'Formal', text: 'fail', tone: 'bad', title: 'Formal Check fail' },
      { key: 'ci', label: 'CI', text: 'pending', tone: 'warn', title: 'CI pending · CI pre-gate auto' },
      { key: 'fast', text: 'Fast-path', tone: 'info', title: 'Behavior Check covered by Harness' },
      { key: 'head_sha', text: '0123456', title: 'Commit' }
    ])
    expect(evidencePills(ev('mechanical_verify', { pr_number: 9 }), null)).toEqual([{ key: 'pr_number', text: 'Change #9', href: null, title: 'Change #9' }])
    expect(evidencePills(ev('mechanical_verify', { pr_number: { toString: null }, branch: 'b' }), null)).toEqual([{ key: 'branch', text: 'b', title: 'Branch b' }])
    for (const mechanical_checks of [null, 'bogus', { status: 'fail' }, 'pending']) {
      expect(evidencePills(ev('mechanical_verify', { ...full, mechanical_checks, local_layer_a: 'pass' }), null).map(p => p.key)).not.toContain('fast')
    }
  })
  test('branch fallback and partial receipts', () => {
    const b = { pr_number: 0, branch: 'f'.repeat(50), base_branch: 'main', mechanical_checks: 'skipped', ci_gate: 'skipped', formal_spec: 'weird' }
    expect(evidencePills(ev('mechanical_verify', b), links('a/b'))).toEqual([
      { key: 'branch', text: `${'f'.repeat(48)} → main`, title: `Branch ${'f'.repeat(50)} → main` },
      { key: 'harness', label: 'Harness', text: 'skipped', tone: 'muted', title: 'Harness skipped' },
      { key: 'ci', label: 'CI', text: 'skipped', tone: 'muted', title: 'CI skipped' }
    ])
    expect(evidencePills(ev('mechanical_verify', { branch: 'f', base_branch: 5 }), null)).toEqual([{ key: 'branch', text: 'f', title: 'Branch f' }])
    expect(evidencePills(ev('mechanical_verify', { pr_number: '3', branch: 'f' }), null)).toEqual([{ key: 'pr_number', text: 'Change #3', href: null, title: 'Change #3' }])
    expect(evidencePills(ev('mechanical_verify', { pr_number: -1, branch: '' }), null)).toEqual([])
    expect(evidencePills(ev('mechanical_verify', { pr_number: 1.5, branch: 5 }), null)).toEqual([])
    expect(evidencePills(ev('mechanical_verify', { blackbox_mode: 'other', head_sha: 5 }), null)).toEqual([])
    expect(evidencePills(ev('mechanical_verify', { head_sha: '' }), null)).toEqual([])
  })
  test('CI pre-gate suffix only with a status and a known policy', () => {
    expect(evidencePills(ev('mechanical_verify', { ci_gate: { status: 'pass', policy: 'bogus' } }), null)).toEqual([{ key: 'ci', label: 'CI', text: 'pass', tone: 'ok', title: 'CI pass' }])
    expect(evidencePills(ev('mechanical_verify', { ci_gate: { status: 'fail', policy: 'never' } }), null)).toEqual([{ key: 'ci', label: 'CI', text: 'fail', tone: 'bad', title: 'CI fail · CI pre-gate never' }])
    expect(evidencePills(ev('mechanical_verify', { ci_gate: { policy: 'auto' } }), null)).toEqual([])
  })
})

describe('scanEvidence', () => {
  const e: Evidence = { foo: '1', head_sha: 'abc', pr_number: 5, branch: 'b', base_branch: 'm', bar: '', baz: null, qux: { a: 1 }, holdout: 'x' }
  test('ranked top pills and the count of further safe keys', () => {
    const d = ev('land_change', e)
    const s = scanEvidence(d, null)
    expect(s.top.map(p => p.key)).toEqual(['pr_number', 'branch', 'head_sha'])
    expect(s.more).toBe(2)
    const s1 = scanEvidence(d, null, 1)
    expect(s1.top.map(p => p.key)).toEqual(['pr_number'])
    expect(s1.more).toBe(5)
    expect(scanEvidence(d, null, 0)).toEqual({ top: [], more: 6 })
    const s2 = scanEvidence(d, null, 2)
    expect(s2.top.map(p => p.key)).toEqual(['pr_number', 'branch'])
    expect(s2.more).toBe(3)
  })
  test('base branch ranks before head; unknown keys keep their order', () => {
    expect(scanEvidence(ev('x', { z: 'z', a: 'a', head_sha: 'h', base_branch: 'm' }), null, 4).top.map(p => p.key)).toEqual(['base_branch', 'head_sha', 'z', 'a'])
    expect(scanEvidence(ev('x', { z: 'z', a: 'a', y: 'y', w: 'w' }), null)).toEqual({ top: scanEvidence(ev('x', { z: 'z', a: 'a', y: 'y' }), null, 9).top, more: 1 })
    expect(scanEvidence(ev('x', { base_branch: 'm', x: '1' }), null, 1)).toEqual({ top: [{ key: 'base_branch', label: 'base branch', text: 'm', title: 'base_branch m' }], more: 1 })
    expect(scanEvidence(null, null)).toEqual({ top: [], more: 0 })
    expect(scanEvidence(ev('land_change', { branch: 'b', change_id: 5 }), null, 1).top.map(p => p.key)).toEqual(['change_id'])
  })
  test('automated checks keep their fixed order with one extra slot', () => {
    const d = ev('mechanical_verify', { pr_number: 9, mechanical_checks: 'pass', formal_spec: 'pass', ci_gate: 'pass', blackbox_mode: 'mechanical_only', head_sha: 'abc' })
    const s = scanEvidence(d, null)
    expect(s.top.map(p => p.key)).toEqual(['pr_number', 'harness', 'formal', 'ci'])
    expect(s.more).toBe(2)
    const s2 = scanEvidence(d, null, 2)
    expect(s2.top.map(p => p.key)).toEqual(['pr_number', 'harness', 'formal'])
    expect(s2.more).toBe(3)
    expect(scanEvidence(ev('mechanical_verify', { pr_number: 9 }), null)).toEqual({ top: [{ key: 'pr_number', text: 'Change #9', href: null, title: 'Change #9' }], more: 0 })
  })
})

describe('host-path evidence (older backend)', () => {
  const d = ev('spawn_verify', { card_id: 't_1', acceptance_path: '/home/me/.hermes/plugin-data/factonio/runs/ws/acceptance.md', manifest_path: '~/x/m.json', repo_path: 'C:\\r', files: ['/home/me/r/.factonio/verify.md'], summary: 'reviewers disagree...', range: '3f80d2a..a0d89dd' })
  test('pills and the +N more count never include a host-path value; other evidence still renders', () => {
    const pills = evidencePills(d, null)
    expect(pills.map(p => p.key)).toEqual(['card_id', 'summary', 'range'])
    expect(JSON.stringify(pills)).not.toMatch(/home|plugin-data|~\/|C:/)
    expect(scanEvidence(d, null, 1).more).toBe(3)
    expect(scanEvidence(ev('x', { a: '/tmp/x', b: 'plugin-data/y' }), null)).toEqual({ top: [], more: 0 })
  })
})

describe('trailWsLabel', () => {
  test('strips the owner-repo prefix', () => {
    expect(trailWsLabel(null, [])).toBe('Ungrouped')
    expect(trailWsLabel('acme-api-feat', ['acme/api'])).toBe('feat')
    expect(trailWsLabel('other', ['acme/api'])).toBe('other')
  })
})

describe('routine / attention / importance', () => {
  const routine = dec('r', { decision: 'change_gate', actor: 'bot', phase: 'gate', result: 'pass' })
  test('isRoutineDecision', () => {
    expect(isRoutineDecision(routine)).toBe(true)
    expect(isRoutineDecision({ ...routine, decision: ' CHANGE_GATE ' })).toBe(true)
    expect(isRoutineDecision({ ...routine, decision: 'pr_gate' })).toBe(true)
    expect(isRoutineDecision({ ...routine, decision: 'pr_gate', result: 'refused' })).toBe(false)
    expect(isRoutineDecision({ ...routine, decision: 'merge_pr' })).toBe(false)
    expect(isRoutineDecision({ ...routine, decision: 'bootstrap_verify', result: 'fail' })).toBe(true)
    expect(isRoutineDecision({ ...routine, actor: 'Human ' })).toBe(false)
    expect(isRoutineDecision({ ...routine, supersedes_id: 'x' })).toBe(false)
    expect(isRoutineDecision({ ...routine, phase: 'Escape' })).toBe(false)
    expect(isRoutineDecision({ ...routine, phase: 'retro' })).toBe(false)
    expect(isRoutineDecision({ ...routine, result: 'ERROR' })).toBe(false)
    expect(isRoutineDecision({ ...routine, result: 'escalated' })).toBe(false)
    expect(isRoutineDecision({ ...routine, decision: 'land_change' })).toBe(false)
    expect(isRoutineDecision(null)).toBe(false)
    expect(isRoutineDecision(undefined)).toBe(false)
  })
  test('isAttentionDecision', () => {
    const audit = new Set<unknown>(['r'])
    expect(isAttentionDecision(null, audit)).toBe(false)
    expect(isAttentionDecision(routine, audit)).toBe(true)
    expect(isAttentionDecision({ ...routine, is_superseded: true }, audit)).toBe(false)
    expect(isAttentionDecision(routine, null)).toBe(false)
    expect(isAttentionDecision({ ...routine, phase: 'watchdog' }, null)).toBe(false)
    expect(isAttentionDecision(routine, {} as unknown as Set<unknown>)).toBe(false)
    const m = dec('m', { decision: 'land_change', phase: 'merge', result: 'merged' })
    expect(isAttentionDecision(m, undefined)).toBe(false)
    expect(isAttentionDecision({ ...m, phase: ' Escape' }, undefined)).toBe(true)
    expect(isAttentionDecision({ ...m, phase: 'watchdog' }, undefined)).toBe(true)
    expect(isAttentionDecision({ ...m, result: 'FAIL' }, undefined)).toBe(true)
    expect(isAttentionDecision({ ...m, result: 'needs_input' }, new Set())).toBe(true)
  })
  test('trailImportance', () => {
    const m = dec('m', { decision: 'land_change', phase: 'merge', result: 'merged' })
    expect(trailImportance(null, null)).toBe('key')
    expect(trailImportance(m, null)).toBe('key')
    expect(trailImportance(routine, null)).toBe('routine')
    expect(trailImportance(routine, new Set(['r']))).toBe('attention')
    expect(trailImportance(routine, {} as unknown as Set<unknown>)).toBe('routine')
    expect(trailImportance({ ...m, phase: 'ESCAPE' }, null)).toBe('attention')
    expect(trailImportance({ ...m, phase: 'watchdog' }, null)).toBe('attention')
    expect(trailImportance({ ...m, result: 'Inconclusive' }, null)).toBe('attention')
    expect(trailImportance({ ...routine, result: 'fail' }, null)).toBe('attention')
    expect(trailImportance({ ...m, result: 'blocked' }, null)).toBe('key')
    expect(trailImportance({ ...m, decision: 'override_gate' }, null)).toBe('attention')
    expect(trailImportance({ ...m, decision: 'Gate_Policy_Change' }, null)).toBe('attention')
  })
})

describe('decisionMatchesQuery', () => {
  const d = dec('d_42', { decision: 'change_gate', why: 'Because CI', result: 'merged', card_id: 't_card', workstream: 'acme-api-x', repo_slug: 'acme-repo', phase: 'implement', actor: 'robot', evidence: { pr_number: 5, note: 'holdout x', secret: 'plain' } })
  test('empty queries match everything, even null rows', () => {
    for (const q of ['', '   ', null, undefined]) expect(decisionMatchesQuery(null, q)).toBe(true)
    expect(decisionMatchesQuery(null, 'x')).toBe(false)
  })
  test('matches every public field case-insensitively', () => {
    for (const q of ['CHANGE_GATE', ' gate check ', 'because', 'MERGED', 't_card', 'acme-api', 'acme-repo', 'd_42', 'implement', 'build', 'robot', '"pr_number":5', 'plain']) {
      expect(decisionMatchesQuery(d, q)).toBe(true)
    }
    for (const q of ['note', 'zzz', 'holdout', 'HOLDOUT x']) expect(decisionMatchesQuery(d, q)).toBe(false)
  })
  test('holdout-tainted fields never match; missing evidence reads as {}', () => {
    expect(decisionMatchesQuery(dec('a', { why: 'holdout secret' }), 'secret')).toBe(false)
    expect(decisionMatchesQuery(dec('a'), '{}')).toBe(true)
    const throwing = { get boom(): string { throw new Error('x') } } as unknown as Evidence
    expect(decisionMatchesQuery(dec('a', { why: 'visible', evidence: throwing }), 'stryker')).toBe(false)
    expect(decisionMatchesQuery(dec('a', { why: 'visible', evidence: throwing }), 'visible')).toBe(true)
    expect(decisionMatchesQuery(dec('a', { evidence: throwing }), '{}')).toBe(false)
    expect(decisionMatchesQuery(dec('a', { card_id: 5 as unknown as string }), '5')).toBe(false)
  })
  test('property: the row id always matches itself', () => {
    fc.assert(fc.property(fc.stringMatching(/^[a-z0-9]{1,8}$/), id => decisionMatchesQuery(dec(id), id.toUpperCase())), FC)
  })
})

describe('foldRoutineDecisions / foldText', () => {
  const r = (id: string, day: number, h: number, extra: Partial<TrailDecision> = {}) => dec(id, { decision: 'change_gate', phase: 'gate', actor: 'bot', result: 'pass', ts: at(day, h, 5), ...extra })
  test('folds same-code same-day routine runs of two or more', () => {
    const r1 = r('r1', 27, 10)
    const r2 = r('r2', 27, 9, { result: 'fail' })
    const r3 = r('r3', 27, 8, { result: 'pending', decision: ' Change_Gate' })
    const r4 = dec('r4', { decision: 'land_change', ts: at(27, 7, 0) })
    const r5 = r('r5', 27, 6, { decision: 'bootstrap_verify' })
    const r6 = r('r6', 27, 5)
    const r7 = r('r7', 26, 23)
    const out = foldRoutineDecisions([r1, null, r2, r3, r4, r5, r6, undefined, r7])
    expect(out).toEqual([
      { kind: 'fold', key: 'fold:r1', decision: 'change_gate', phase: 'gate', rows: [r1, r2, r3], count: 3, passed: 1, blocked: 1, other: 1, from: fmtTrailClock(r3.ts), to: fmtTrailClock(r1.ts) },
      { kind: 'row', d: r4 }, { kind: 'row', d: r5 }, { kind: 'row', d: r6 }, { kind: 'row', d: r7 }
    ])
  })
  test('pairs fold, codes split runs, missing ts share the unknown day', () => {
    const a = r('a', 27, 10, { phase: null, ts: null })
    const b = r('b', 27, 9, { ts: 'garbage' })
    const c = r('c', 27, 8, { decision: 'bootstrap_verify' })
    const e = r('e', 27, 7, { decision: 'bootstrap_verify', result: 'blocked' })
    const out = foldRoutineDecisions([a, b, c, e])
    expect(out).toEqual([
      { kind: 'fold', key: 'fold:a', decision: 'change_gate', phase: '', rows: [a, b], count: 2, passed: 2, blocked: 0, other: 0, from: '—', to: '—' },
      { kind: 'fold', key: 'fold:c', decision: 'bootstrap_verify', phase: 'gate', rows: [c, e], count: 2, passed: 1, blocked: 1, other: 0, from: fmtTrailClock(e.ts), to: fmtTrailClock(c.ts) }
    ])
    expect(foldRoutineDecisions(null)).toEqual([])
    expect(foldRoutineDecisions('x' as unknown as TrailDecision[])).toEqual([])
    const human = r('h', 27, 6, { actor: 'human' })
    expect(foldRoutineDecisions([r('x', 27, 9), human, r('y', 27, 5)]).map(i => i.kind)).toEqual(['row', 'row', 'row'])
  })
  test('custom routine predicate', () => {
    const m1 = dec('m1', { decision: 'land_change', ts: at(27, 9, 0) })
    const m2 = dec('m2', { decision: 'land_change', ts: at(27, 8, 0) })
    expect(foldRoutineDecisions([m1, m2], () => true).map(i => i.kind)).toEqual(['fold'])
    expect(foldRoutineDecisions([m1, m2], d => d.id === 'm1').map(i => i.kind)).toEqual(['row', 'row'])
    expect(foldRoutineDecisions([r('x', 27, 9), r('y', 27, 8)], () => false).map(i => i.kind)).toEqual(['row', 'row'])
  })
  test('property: folding preserves every row in order', () => {
    const arb = fc.array(fc.record({ code: fc.constantFrom('change_gate', 'bootstrap_verify', 'land_change'), day: fc.integer({ min: 26, max: 27 }), present: fc.boolean() }), { maxLength: 12 })
    fc.assert(fc.property(arb, specs => {
      const rows = specs.map((s, i) => (s.present ? r(`i${i}`, s.day, 5, { decision: s.code }) : null))
      const out = foldRoutineDecisions(rows)
      const flat = out.flatMap(item => (item.kind === 'fold' ? item.rows : [item.d]))
      expect(flat).toEqual(rows.filter((x): x is TrailDecision => x !== null))
      for (const item of out) if (item.kind === 'fold') expect(item.count).toBeGreaterThanOrEqual(2)
    }), FC)
  })
  test('foldText', () => {
    const f = { passed: 3, blocked: 0, other: 0, count: 3, decision: 'change_gate', from: '09:00', to: '10:05' } as TrailFold
    expect(foldText(f)).toEqual({ lead: '3 routine change_gate checks', detail: '3 passed', span: '09:00–10:05' })
    expect(foldText({ ...f, passed: 0, blocked: 1, other: 2 })).toEqual({ lead: '3 routine change_gate checks', detail: '0 passed, 1 blocked, 2 other', span: '09:00–10:05' })
    expect(foldText({ ...f, from: '10:05' }).span).toBe('10:05')
  })
})

describe('groupTrailRows', () => {
  afterEach(() => { setSystemTime() })
  test('calendar-day groups with Today / Yesterday labels', () => {
    const now = new Date(2026, 10, 27, 12, 0).getTime()
    const g1 = dec('g1', { decision: 'change_gate', actor: 'bot', ts: at(27, 10, 5), result: 'pass' })
    const g2 = dec('g2', { decision: 'change_gate', actor: 'bot', ts: at(27, 9, 0), result: 'pass' })
    const m = dec('m', { decision: 'land_change', ts: at(27, 8, 0) })
    const y = dec('y', { decision: 'land_change', ts: at(26, 8, 0) })
    const o = dec('o', { ts: at(20, 8, 0) })
    const t2 = dec('t2', { ts: at(27, 1, 0) })
    const u = dec('u')
    const groups = groupTrailRows([g1, null, g2, m, y, o, t2, u], now)
    expect(groups.map(g => [g.key, g.label, g.count])).toEqual([
      ['2026-11-27', `Today · ${shortDay(27)}`, 3],
      ['2026-11-26', `Yesterday · ${shortDay(26)}`, 1],
      ['2026-11-20', '2026-11-20', 1],
      ['2026-11-27', `Today · ${shortDay(27)}`, 1],
      ['unknown', 'Unknown date', 1]
    ])
    expect(groups[0]?.items).toEqual(foldRoutineDecisions([g1, g2, m]))
    expect(groups[0]?.items.length).toBe(2)
    expect(groupTrailRows(null, now)).toEqual([])
    expect(groupTrailRows(undefined)).toEqual([])
  })
  test('defaults now to the current clock', () => {
    setSystemTime(new Date(2026, 10, 27, 12, 0))
    expect(groupTrailRows([dec('a', { ts: at(26, 3, 0) })])[0]?.label).toBe(`Yesterday · ${shortDay(26)}`)
  })
})

describe('buildSupersessionChains', () => {
  test('transitive priors, missing ids, cycles and duplicates', () => {
    const a = dec('a')
    const b = dec('b', { supersedes_id: 'a' })
    const c = dec('c', { supersedes_id: 'b' })
    const d = dec('d', { supersedes_id: 'zz' })
    const x = dec('x', { supersedes_id: 'y' })
    const y = dec('y', { supersedes_id: 'x' })
    const s = dec('s', { supersedes_id: 's' })
    const dup = dec('b', { supersedes_id: 'zz' })
    const chains = buildSupersessionChains([c, null, b, a, d, x, y, s, dup, dec('', { supersedes_id: 'a' })])
    expect(chains).toEqual({
      c: { priors: [b, a], missing: [] },
      b: { priors: [a], missing: [] },
      d: { priors: [], missing: ['zz'] },
      x: { priors: [y], missing: [] },
      y: { priors: [x], missing: [] },
      s: { priors: [], missing: [] }
    })
    expect(chains.c?.priors[0]).toBe(b)
    expect(buildSupersessionChains(null)).toEqual({})
    expect(buildSupersessionChains([dec('q', { supersedes_id: '' })])).toEqual({})
  })
  test('stops after 50 hops', () => {
    const rows = Array.from({ length: 60 }, (_, i) => dec(`n${i}`, i < 59 ? { supersedes_id: `n${i + 1}` } : {}))
    const chains = buildSupersessionChains(rows)
    expect(chains.n0?.priors.length).toBe(50)
    expect(chains.n0?.priors[49]?.id).toBe('n50')
    expect(chains.n0?.missing).toEqual([])
    expect(chains.n9?.priors.length).toBe(50)
    expect(chains.n10?.priors.length).toBe(49)
  })
  test('property: random graphs terminate with unique bounded priors', () => {
    const arb = fc.array(fc.option(fc.integer({ min: 0, max: 9 }), { nil: undefined }), { maxLength: 10 })
    fc.assert(fc.property(arb, links => {
      const rows = links.map((l, i) => dec(`k${i}`, l === undefined ? {} : { supersedes_id: `k${l}` }))
      const chains = buildSupersessionChains(rows)
      expect(Object.keys(chains).sort()).toEqual(rows.filter(row => row.supersedes_id).map(row => row.id).sort())
      for (const [id, ch] of Object.entries(chains)) {
        const ids = ch.priors.map(p => p.id)
        expect(new Set(ids).size).toBe(ids.length)
        expect(ids.includes(id)).toBe(false)
        expect(ch.missing.length).toBeLessThanOrEqual(1)
      }
    }), FC)
  })
})

describe('summarizeTrailAudit', () => {
  const none: AuditSummary = { available: false, clean: false, findings: [], counts: [], inspected: null, ids: new Set(), byId: new Map() }
  test('non-payloads are unavailable', () => {
    expect(summarizeTrailAudit({ findings: [] }, new Error('x'))).toEqual(none)
    expect(summarizeTrailAudit(null, null)).toEqual(none)
    expect(summarizeTrailAudit([], null)).toEqual(none)
    expect(summarizeTrailAudit({ findings: 'x' }, null)).toEqual(none)
    expect(summarizeTrailAudit({ findings: [], ok: false }, null)).toEqual(none)
  })
  test('scrubbed findings, counts, ids and byId', () => {
    const v1 = { kind: 'gate_loosening', label: 'gate loosening', decisionId: 'd1', message: 'loosened', severity: 'low', decision: 'change_gate' }
    const v2 = { kind: 'weak_evidence', label: 'weak evidence', decisionId: 'd1', message: 'weak evidence', severity: 'medium', decision: null }
    const v3 = { kind: 'missing_evidence', label: 'missing evidence', decisionId: 'd2', message: 'missing evidence', severity: 'low', decision: null }
    const v4 = { kind: 'missing_evidence', label: 'missing evidence', decisionId: 'd3', message: 'm', severity: 'high', decision: null }
    const findings = [
      { kind: 'gate_loosening', decision_id: 'd1', message: 'loosened', severity: 'low', decision: 'change_gate' },
      { kind: 'weak_evidence', decision_id: 'd1' },
      { kind: 'missing_evidence', decision_id: 'd2', severity: 'bogus', message: 'holdout leak', decision: 'holdout_x' },
      { kind: 'bogus', decision_id: 'd3' },
      { kind: 'unclosed_escalation', decision_id: 'holdout-1' },
      { kind: 'weak_evidence', decision_id: '  ' },
      { kind: 'missing_evidence', decision_id: 'd3', message: 'm', severity: 'high' },
      null, 'x'
    ]
    const s = summarizeTrailAudit({ ok: true, findings, inspected: 12 }, null)
    expect(s).toEqual({
      available: true, clean: false, findings: [v1, v2, v3, v4],
      counts: [['gate_loosening', 1], ['weak_evidence', 1], ['missing_evidence', 2]],
      inspected: 12, ids: new Set(['d1', 'd2', 'd3']), byId: new Map([['d1', [v1, v2]], ['d2', [v3]], ['d3', [v4]]])
    })
    const m = summarizeTrailAudit({ findings: [{ kind: 'unclosed_escalation', decision_id: 'e' }, { kind: 'gate_loosening', decision_id: 'e', severity: 'medium' }] }, null)
    expect(m.findings.map(f => f.severity)).toEqual(['medium', 'medium'])
    expect(m.counts).toEqual([['gate_loosening', 1], ['unclosed_escalation', 1]])
    expect(summarizeTrailAudit({ findings: [{ kind: 'gate_loosening', decision_id: 'g' }] }, null).findings[0]?.severity).toBe('high')
  })
  test('clean audit and the inspected count', () => {
    expect(summarizeTrailAudit({ findings: [], inspected: 0 }, null)).toEqual({ ...none, available: true, clean: true, inspected: 0 })
    for (const inspected of [-1, 1.5, '3', Number.NaN, 2 ** 60]) expect(summarizeTrailAudit({ findings: [], inspected }, null).inspected).toBeNull()
    expect(summarizeTrailAudit({ findings: [], inspected: 1 }, undefined).inspected).toBe(1)
  })
})

describe('formatDecisionCountMeta', () => {
  test('omits zero parts', () => {
    expect(formatDecisionCountMeta()).toBe('0 shown')
    expect(formatDecisionCountMeta({})).toBe('0 shown')
    expect(formatDecisionCountMeta({ shown: 14, routineHidden: 10, supersededHidden: 2 })).toBe('14 shown · 10 routine · 2 superseded hidden')
    expect(formatDecisionCountMeta({ shown: 1, supersededHidden: 3 })).toBe('1 shown · 3 superseded hidden')
    expect(formatDecisionCountMeta({ routineHidden: 1 })).toBe('0 shown · 1 routine hidden')
    expect(formatDecisionCountMeta({ shown: -1, routineHidden: 1.5, supersededHidden: '2' })).toBe('0 shown')
    expect(formatDecisionCountMeta({ shown: Number.POSITIVE_INFINITY, routineHidden: 0, supersededHidden: Number.NaN })).toBe('0 shown')
  })
  test('property: shown count leads the text', () => {
    fc.assert(fc.property(fc.nat(1000), fc.nat(5), (n, h) => {
      const s = formatDecisionCountMeta({ shown: n, routineHidden: h })
      expect(s).toBe(h ? `${n} shown · ${h} routine hidden` : `${n} shown`)
    }), FC)
  })
})

describe('trailPath', () => {
  test('query parts in order, encoded', () => {
    expect(trailPath()).toBe('/trail?limit=200')
    expect(trailPath({})).toBe('/trail?limit=200')
    expect(trailPath({ workstream: 'a b', limit: 5, signal: 'key', q: 'x&y' })).toBe('/trail?workstream=a%20b&limit=5&signal=key&q=x%26y')
    expect(trailPath({ workstream: '', signal: 'all', q: '' })).toBe('/trail?limit=200')
    expect(trailPath({ workstream: null, signal: null, q: null, limit: 0 })).toBe('/trail?limit=0')
  })
  test('property: workstream and q round-trip', () => {
    fc.assert(fc.property(fc.string({ minLength: 1, maxLength: 6 }), fc.string({ minLength: 1, maxLength: 6 }), (workstream, q) => {
      const p = new URLSearchParams(trailPath({ workstream, q }).slice('/trail?'.length))
      expect(p.get('workstream')).toBe(workstream)
      expect(p.get('q')).toBe(q)
    }), FC)
  })
})

describe('validateDecisionDraft', () => {
  const ok = { decision: 'override_gate', why: 'because', phase: 'gate' }
  test('required fields', () => {
    const required = { decision: 'A decision code is required.', why: 'Explain why; a future reader needs it.', phase: 'Choose a phase.' }
    expect(validateDecisionDraft(null)).toEqual(required)
    expect(validateDecisionDraft(undefined)).toEqual(required)
    expect(validateDecisionDraft({ decision: '  ', why: ' \n ', phase: 'Gate' })).toEqual(required)
    expect(validateDecisionDraft(ok)).toEqual({})
    expect(validateDecisionDraft({ ...ok, phase: 'retro', decision: ' a ' })).toEqual({})
    expect(validateDecisionDraft({ ...ok, decision: 5 })).toEqual({})
    expect(validateDecisionDraft({ ...ok, phase: 5 })).toEqual({ phase: 'Choose a phase.' })
  })
  test('decision code without spaces', () => {
    for (const decision of ['a b', 'a\tb']) expect(validateDecisionDraft({ ...ok, decision })).toEqual({ decision: 'Use a short code without spaces, e.g. override_gate.' })
  })
  test('workstream slug', () => {
    const err = { workstream: 'Workstream must be a Workstream slug (letters, digits, . _ -).' }
    for (const workstream of ['ok-1.x_y', '  ', '', 'a'.repeat(128), ' t ']) expect(validateDecisionDraft({ ...ok, workstream })).toEqual({})
    for (const workstream of ['-bad', 'a..b', 'a'.repeat(129), 'a b', 'é']) expect(validateDecisionDraft({ ...ok, workstream })).toEqual(err)
  })
  test('evidence JSON object of at most 16 KiB', () => {
    const errOf = (evidence: unknown) => validateDecisionDraft({ ...ok, evidence } as LooseDecisionDraft).evidence
    expect(errOf('')).toBeUndefined()
    expect(errOf('   ')).toBeUndefined()
    expect(errOf(' {"a":1} ')).toBeUndefined()
    expect(errOf('{bad')).toBe('Evidence is not valid JSON.')
    for (const bad of ['[1]', 'null', '"x"', 5]) expect(errOf(bad)).toBe('Evidence must be a JSON object.')
    expect(errOf(`{"a":"${'x'.repeat(16384 - 8)}"}`)).toBeUndefined()
    expect(errOf(`{"a":"${'x'.repeat(16384 - 7)}"}`)).toBe('Evidence must be 16 KiB or less.')
    expect(errOf(`{"a":"${'é'.repeat(8189)}"}`)).toBe('Evidence must be 16 KiB or less.')
    expect(errOf(`{"a":"${'é'.repeat(8188)}"}`)).toBeUndefined()
  })
  test('property: a valid draft has no errors', () => {
    const phases = ['define', 'design', 'build', 'verify', 'publish', 'gate', 'merge', 'intake', 'harness', 'eval', 'escape', 'watchdog', 'retro']
    fc.assert(fc.property(fc.stringMatching(/^[a-z_]{1,10}$/), fc.constantFrom(...phases), fc.stringMatching(/^\S.{0,8}$/), (decision, phase, why) => {
      expect(validateDecisionDraft({ decision, phase, why })).toEqual({})
    }), FC)
  })
})

describe('humanDecisionBody / decisionDraftFor', () => {
  test('confirmed body without actor; optional fields trimmed and dropped when empty', () => {
    const f = { decision: ' override_gate ', phase: 'gate', why: ' why ', result: ' ok ', repo: '', workstream: 't', card_id: '  ', evidence: ' {"a":1} ', confirm: true }
    const body = humanDecisionBody(f, dec('d1'))
    expect(body).toStrictEqual({ decision: 'override_gate', phase: 'gate', why: 'why', confirmed: true, result: 'ok', workstream: 't', supersedes_id: 'd1', evidence: { a: 1 } })
    expect('actor' in body).toBe(false)
    expect(humanDecisionBody({ decision: 'x', phase: 'gate', why: 'y', repo: 'r', card_id: 'c' }, null)).toStrictEqual({ decision: 'x', phase: 'gate', why: 'y', confirmed: true, repo: 'r', card_id: 'c' })
    expect(humanDecisionBody({ decision: 'x', phase: 'gate', why: 'y', evidence: '  ' }, dec(''))).toStrictEqual({ decision: 'x', phase: 'gate', why: 'y', confirmed: true })
  })
  test('an idempotency key is appended only when given', () => {
    const f = { decision: 'x', phase: 'gate', why: 'y' }
    expect(humanDecisionBody(f, null, 'dk_1')).toStrictEqual({ decision: 'x', phase: 'gate', why: 'y', confirmed: true, idempotency_key: 'dk_1' })
    for (const k of [undefined, null, '']) expect('idempotency_key' in humanDecisionBody(f, null, k)).toBe(false)
  })
  test('null draft pins String(undefined)', () => {
    expect(humanDecisionBody(null, undefined)).toStrictEqual({ decision: 'undefined', phase: undefined, why: 'undefined', confirmed: true })
  })
  test('decisionDraftFor', () => {
    const blank = { phase: 'gate', decision: '', why: '', result: '', repo: '', workstream: 't1', card_id: '', evidence: '', confirm: false }
    expect(decisionDraftFor(null, 't1')).toEqual(blank)
    expect(decisionDraftFor(undefined, null)).toEqual({ ...blank, workstream: '' })
    const t = dec('x', { phase: 'merge', decision: 'override_gate', repo_slug: 'acme-api', workstream: 't', card_id: 'c' })
    expect(decisionDraftFor(t, 'ignored')).toEqual({ ...blank, phase: 'merge', decision: 'override_gate', repo: 'acme-api', workstream: 't', card_id: 'c' })
    expect(decisionDraftFor(dec('x', { phase: 'verify-diff', decision: 'change_gate', workstream: '  ', repo_slug: 'holdout-x' }), 't')).toEqual({ ...blank, workstream: '', decision: 'override_change_gate' })
    expect(decisionDraftFor(dec('x', { phase: 'implement' }), 't')).toEqual({ ...blank, workstream: '', phase: 'build', decision: 'override_decision' })
    expect(decisionDraftFor(dec('x', { decision: 'x_override_y' }), 't').decision).toBe('override_x_override_y')
    expect(OPTIONAL_DECISION_FIELDS).toEqual(['result', 'repo', 'workstream', 'card_id', 'evidence'])
  })
})

describe('trailFilterPredicate', () => {
  const k = dec('k', { decision: 'land_change', repo_slug: 'r1', workstream: 't1', phase: 'merge', result: 'merged' })
  const rt = dec('rt', { decision: 'change_gate', actor: 'bot', repo_slug: 'r1', workstream: 't1', phase: 'gate', result: 'pass' })
  const a1 = dec('a1', { decision: 'change_gate', actor: 'bot', phase: 'gate', result: 'pass' })
  const s1 = dec('s1', { decision: 'land_change', phase: 'escape' })
  const esc = dec('esc', { decision: 'land_change', phase: 'escape', is_superseded: true })
  const pred = trailFilterPredicate(new Set(['s1']), new Set(['a1']))
  const shown = (f: object) => [k, rt, a1, s1, esc].filter(d => pred(d, f)).map(d => d.id)
  test('presets', () => {
    expect(shown({ preset: 'all' })).toEqual(['k', 'rt', 'a1', 'esc'])
    expect(shown({ preset: 'all', showSup: true })).toEqual(['k', 'rt', 'a1', 's1', 'esc'])
    expect(shown({ preset: 'key', showSup: true })).toEqual(['k', 's1', 'esc'])
    expect(shown({ preset: 'attention', showSup: true })).toEqual(['a1', 'esc'])
    expect(shown({ showSup: true })).toEqual(['a1', 'esc'])
  })
  test('repo, workstream, phase and query filters', () => {
    expect(shown({ preset: 'all', repo: 'r1' })).toEqual(['k', 'rt'])
    expect(shown({ preset: 'all', workstream: 't1', phase: 'gate' })).toEqual(['rt'])
    expect(shown({ preset: 'all', q: 'land', showSup: true })).toEqual(['k', 's1', 'esc'])
    expect(shown({ preset: 'all', repo: '', workstream: null, phase: undefined, q: '' })).toEqual(['k', 'rt', 'a1', 'esc'])
    expect(trailFilterPredicate(new Set(), null)(rt, { preset: 'attention' })).toBe(false)
  })
})

describe('designApprovalState', () => {
  const card = { id: 'c1', phase: 'design', status: 'done', created_at: 100 } as Card
  const row = (id: string, decision: string, ts: string, extra: Partial<TrailDecision> = {}) => dec(id, { decision, ts, card_id: 'c1', ...extra })
  test('only finished non-candidate design cards', () => {
    expect(designApprovalState(null, [], [])).toBeNull()
    expect(designApprovalState({ ...card, phase: 'implement' }, [], [])).toBeNull()
    expect(designApprovalState({ ...card, arena_role: 'candidate' }, [], [])).toBeNull()
    expect(designApprovalState({ ...card, status: 'running' }, [], [])).toBeNull()
    expect(designApprovalState({ ...card, status: 'review', arena_role: 'judge' }, null, null)).toBe('awaiting')
    expect(designApprovalState(card, undefined, undefined)).toBe('awaiting')
  })
  test('newest active approval or revision row decides', () => {
    const ap = row('ap', 'approve_design', '2026-01-01T00:00:00Z')
    const rv = row('rv', 'request_design_revision', '2026-01-02T00:00:00Z')
    expect(designApprovalState(card, [], [ap])).toBe('approved')
    expect(designApprovalState(card, [], [rv])).toBe('revising')
    expect(designApprovalState(card, [], [ap, rv])).toBe('revising')
    expect(designApprovalState(card, [], [rv, ap])).toBe('revising')
    expect(designApprovalState(card, [], [row('x', ' DESIGN_APPROVED ', 'garbage'), row('y', 'design_revision_requested', '2026-01-01T00:00:00Z')])).toBe('revising')
    expect(designApprovalState(card, [], [row('x', 'design_approved', '2026-01-03T00:00:00Z'), rv])).toBe('approved')
    expect(designApprovalState(card, [], [{ ...ap, is_superseded: true }, null])).toBe('awaiting')
    expect(designApprovalState(card, [], [{ ...ap, card_id: 'c2' }])).toBe('awaiting')
    expect(designApprovalState(card, [], [{ ...ap, card_id: null, phase: 'Design' }])).toBe('approved')
    expect(designApprovalState(card, [], [{ ...ap, card_id: '', phase: 'merge' }])).toBe('awaiting')
    expect(designApprovalState(card, [], [{ ...ap, card_id: 'c2', phase: 'design' }])).toBe('awaiting')
    expect(designApprovalState(card, [], [row('z', 'land_change', '2026-01-03T00:00:00Z')])).toBe('awaiting')
  })
  test('a newer Implementation card hides the strip unless a row decided', () => {
    const impl = (created_at: number | null, id = 'i1', phase = 'build') => ({ id, phase, created_at }) as Card
    expect(designApprovalState(card, [impl(100)], [])).toBeNull()
    expect(designApprovalState(card, [null, impl(101)], [])).toBeNull()
    expect(designApprovalState(card, [impl(99)], [])).toBe('awaiting')
    expect(designApprovalState(card, [impl(200, 'c1')], [])).toBe('awaiting')
    expect(designApprovalState(card, [impl(200, 'i1', 'verify')], [])).toBe('awaiting')
    expect(designApprovalState({ ...card, created_at: null }, [impl(null)], [])).toBeNull()
    expect(designApprovalState(card, [impl(null)], [])).toBe('awaiting')
    expect(designApprovalState(card, [impl(200)], [row('ap', 'approve_design', '2026-01-01T00:00:00Z')])).toBe('approved')
  })
})

describe('historical deterministic_verify rows', () => {
  const LEGACY_KEYS: Readonly<Record<string, string>> = { mechanical_checks: 'local_layer_a' }
  const legacy = (e: Evidence): Evidence => Object.fromEntries(Object.entries(e).map(([k, v]) => [LEGACY_KEYS[k] ?? k, v === 'mechanical_only' ? 'layer_a_deterministic' : v]))
  const receipts: Evidence[] = [
    { pr_number: 9, mechanical_checks: 'pass', formal_spec: { status: 'fail' }, ci_gate: { status: 'pending', policy: 'auto' }, blackbox_mode: 'mechanical_only', head_sha: '0123456789', extra: 'x' },
    { branch: 'feat', base_branch: 'main', mechanical_checks: { status: 'fail', repo_clean: false }, ci_gate: 'skipped' }
  ]
  test('pills and scan evidence match the canonical mechanical_verify rows exactly', () => {
    for (const e of receipts) {
      expect(evidencePills(ev('deterministic_verify', legacy(e)), links('a/b'))).toEqual(evidencePills(ev('mechanical_verify', e), links('a/b')))
      expect(scanEvidence(ev('deterministic_verify', legacy(e)), null)).toEqual(scanEvidence(ev('mechanical_verify', e), null))
    }
    expect(evidencePills(ev('deterministic_verify', { blackbox_mode: 'layer_a_and_b' }), null)).toEqual([])
  })
  test('a present canonical mechanical_checks wins over local_layer_a, even when malformed', () => {
    const harness = (e: Evidence) => evidencePills(ev('mechanical_verify', e), null).filter(p => p.key === 'harness').map(p => p.text)
    expect(harness({ mechanical_checks: 'fail', local_layer_a: 'pass' })).toEqual(['fail'])
    expect(harness({ mechanical_checks: null, local_layer_a: 'pass' })).toEqual([])
    expect(harness({ local_layer_a: { status: 'skipped' } })).toEqual(['skipped'])
  })
  test('a canonical mechanical_checks removed by redaction never resurrects a legacy pass', () => {
    const tainted: Evidence[] = [
      { pr_number: 9, mechanical_checks: { status: 'fail', detail: 'see holdout/s1.md' }, local_layer_a: 'pass', formal_spec: 'pass' },
      { pr_number: 9, mechanical_checks: 'HOLDOUT', local_layer_a: { status: 'pass' }, formal_spec: 'pass' },
      { pr_number: 9, mechanical_checks: { status: 'fail', n: [[[[[[[['x']]]]]]]] }, local_layer_a: 'pass', formal_spec: 'pass' }
    ]
    for (const decision of ['mechanical_verify', 'deterministic_verify']) {
      for (const e of tainted) {
        const pills = evidencePills(ev(decision, e), null)
        expect(pills.map(p => p.key)).toEqual(['pr_number', 'formal'])
        expect(scanEvidence(ev(decision, e), null).top.some(p => p.key === 'harness')).toBe(false)
      }
    }
  })
})

describe('mixed-era /trail wire reads (canonical workstream / mode first, legacy tenant / kind read-only)', () => {
  const raw = (o: Record<string, unknown>) => ({ id: 'd1', ts: '2026-01-01T00:00:00Z', decision: 'change_gate', ...o }) as unknown as TrailDecision
  test('a historical tenant row reads as workstream; canonical rows keep their identity', () => {
    expect(canonicalDecision(raw({ tenant: 'old-ws' }))).toEqual(raw({ workstream: 'old-ws' }))
    const modern = raw({ workstream: 'new-ws' })
    expect(canonicalDecision(modern)).toBe(modern)
    expect(trailDecisions({ decisions: [raw({ tenant: 'old-ws' }), { ...raw({ workstream: 'new-ws' }), id: 'd2' }] }).map(d => [d.id, d.workstream, 'tenant' in d]))
      .toEqual([['d1', 'old-ws', false], ['d2', 'new-ws', false]])
  })
  test('a present canonical workstream wins over tenant, even null or malformed (fail closed, malformed reads as null)', () => {
    expect(canonicalDecision(raw({ workstream: 'new-ws', tenant: 'old-ws' })).workstream).toBe('new-ws')
    expect(canonicalDecision(raw({ workstream: null, tenant: 'old-ws' })).workstream).toBeNull()
    for (const workstream of [7, {}, true]) {
      expect(canonicalDecision(raw({ workstream, tenant: 'old-ws' })).workstream).toBeNull()
      expect(canonicalDecision(raw({ workstream })).workstream).toBeNull()
    }
    expect(canonicalDecision(raw({ tenant: 5 })).workstream).toBeNull()
    expect(Object.keys(canonicalDecision(raw({ workstream: undefined, tenant: 'old-ws' })))).not.toContain('tenant')
  })
  test('summary by_workstream first, historical by_tenant only when absent, anything else none', () => {
    expect(trailWorkstreamCounts({ by_workstream: { a: 1 }, by_tenant: { b: 2 } })).toEqual({ a: 1 })
    expect(trailWorkstreamCounts({ by_tenant: { b: 2 } })).toEqual({ b: 2 })
    expect(trailWorkstreamCounts({ by_workstream: null, by_tenant: { b: 2 } })).toEqual({})
    expect(trailWorkstreamCounts({ by_workstream: ['a'], by_tenant: { b: 2 } })).toEqual({})
    for (const v of [null, undefined, 'x', [], {}]) expect(trailWorkstreamCounts(v)).toEqual({})
  })
  test('start_workstream evidence mode first, historical kind only when mode is absent', () => {
    const modePill = (evidence: Record<string, unknown>) => evidencePills(raw({ decision: 'start_workstream', evidence }), null).filter(p => p.label === 'mode').map(p => [p.key, p.text])
    expect(modePill({ mode: 'perf' })).toEqual([['mode', 'perf']])
    expect(modePill({ kind: 'bug' })).toEqual([['kind', 'bug']])
    expect(modePill({ mode: 'perf', kind: 'bug' })).toEqual([['mode', 'perf']])
    expect(modePill({ mode: null, kind: 'bug' })).toEqual([])
    expect(modePill({ mode: 3, kind: 'bug' })).toEqual([])
    expect(evidencePills(raw({ decision: 'start_workstream', evidence: { mode: null, kind: 'bug' } }), null)).toEqual([])
  })
  test('a redacted canonical start_workstream mode never resurrects the historical kind', () => {
    expect(evidencePills({ id: 'd', decision: 'start_workstream', evidence: { mode: 'holdout/x', kind: 'bug' } }, null)).toEqual([])
    expect(evidencePills({ id: 'd', decision: 'start_workstream', evidence: { kind: 'bug' } }, null).map(p => p.text)).toEqual(['bug'])
    expect(evidencePills({ id: 'd', decision: 'start_workstream', evidence: { mode: 'bug' } }, null).map(p => p.text)).toEqual(['bug'])
    expect(evidencePills({ id: 'd', decision: 'note', evidence: { mode: 'holdout/x', kind: 'bug' } }, null).map(p => p.key)).toEqual(['kind'])
  })
})

// ctx.rest rejects with "<status>: <body>".
const restErr = (status: number, detail: unknown) => new Error(`${status}: ${JSON.stringify({ detail })}`)

describe('isUnknownIdempotencyKeyError', () => {
  const OLD = 'Unknown field(s): idempotency_key. Allowed fields: card_id, confirmed, decision'
  test('only an older backend\'s 422 naming idempotency_key as unknown', () => {
    expect(isUnknownIdempotencyKeyError(restErr(422, OLD))).toBe(true)
    expect(isUnknownIdempotencyKeyError(restErr(422, 'unknown FIELD(S): foo, idempotency_key. Allowed fields: x'))).toBe(true)
    // The same text on another status, another unknown field (key only in the allowed tail), or other refusals.
    expect(isUnknownIdempotencyKeyError(restErr(409, OLD))).toBe(false)
    expect(isUnknownIdempotencyKeyError(restErr(500, OLD))).toBe(false)
    expect(isUnknownIdempotencyKeyError(restErr(422, 'Unknown field(s): foo. Allowed fields: idempotency_key'))).toBe(false)
    expect(isUnknownIdempotencyKeyError(restErr(422, 'Unknown field(s): tenant. Allowed fields: idempotency_key, workstream'))).toBe(false)
    expect(isUnknownIdempotencyKeyError(restErr(422, 'Unknown field(s): idempotency_keys. Allowed fields: x'))).toBe(false)
    expect(isUnknownIdempotencyKeyError(restErr(422, 'idempotency_key must be at most 128 characters.'))).toBe(false)
    expect(isUnknownIdempotencyKeyError(restErr(422, 'Note: Unknown field(s): idempotency_key.'))).toBe(false)
    for (const e of [new Error('Failed to fetch'), null, undefined, 'x']) expect(isUnknownIdempotencyKeyError(e)).toBe(false)
  })
})

describe('classifyDecisionLookupError', () => {
  test('405 and a generic 404 are rollout skew; a decision 404 is a miss; everything else surfaces', () => {
    expect(classifyDecisionLookupError(restErr(405, 'Method Not Allowed'))).toBe('fallback')
    expect(classifyDecisionLookupError(restErr(404, 'Not Found'))).toBe('fallback')
    expect(classifyDecisionLookupError(new Error('404: '))).toBe('fallback')
    expect(classifyDecisionLookupError(restErr(404, "Decision 'd_abc' not found."))).toBe('not_found')
    expect(classifyDecisionLookupError(restErr(404, 'decision d_abc NOT FOUND'))).toBe('not_found')
    expect(classifyDecisionLookupError(restErr(404, "Decision 'd_abc' not found. Try again"))).toBe('fallback')
    expect(classifyDecisionLookupError(restErr(404, "No Decision 'd_abc' not found."))).toBe('fallback')
    expect(classifyDecisionLookupError(restErr(404, 'Decisions not found.'))).toBe('fallback')
    for (const st of [400, 403, 409, 422, 500, 502, 503]) expect(classifyDecisionLookupError(restErr(st, "Decision 'd' not found."))).toBe('error')
    for (const e of [new Error('Failed to fetch'), null, undefined]) expect(classifyDecisionLookupError(e)).toBe('error')
  })
})

// Pre-rename trail rows are read-only history: a merged `merge_pr` row settles only a positive integer Change.
describe('historical merge_pr trail rows settle units', () => {
  const unit = { number: 5, repo: 'Acme/API' }
  const legacy = (ev: Record<string, string | number | boolean | null>, o: Partial<TrailDecision> = {}) =>
    ({ id: 'd', decision: 'merge_pr', result: 'merged', evidence: ev, ...o }) as TrailDecision
  test('by positive integer change_id / pr_number only, unsuperseded and in the unit repository', () => {
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 })])).toBe(true)
    expect(isUnitMerged(unit, {}, [legacy({ change_id: 5, pr_number: 6 })])).toBe(true)
    expect(isUnitMerged(unit, {}, [legacy({ change_id: null, pr_number: 5 })])).toBe(false)
    for (const bad of ['5', 0, -5, 5.5, true, 'feat/x']) expect(isUnitMerged(unit, {}, [legacy({ pr_number: bad })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ change_id: '5' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 }, { is_superseded: true })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 }, { result: 'refused' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5, repo: 'acme/web' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5, repo: 'acme/api' })])).toBe(true)
  })
  test('a present-but-invalid change_id never falls back to pr_number', () => {
    for (const bad of [null, 'feat/x', true, 0, -1, 5.5]) {
      expect(isUnitMerged({ number: 203, repo: 'acme/api' }, {}, [legacy({ change_id: bad, pr_number: 203 })])).toBe(false)
      expect(isUnitMerged({ number: 203, repo: 'acme/api' }, { governing_trail: [legacy({ change_id: bad, pr_number: 203 })] }, [])).toBe(false)
    }
  })
  test('GET /cards governing_trail settles like /trail rows: repository-matched and unsuperseded only', () => {
    const gov = (...rows: TrailDecision[]) => ({ merged_prs: [], governing_trail: rows })
    expect(isUnitMerged(unit, gov(legacy({ pr_number: 5, repo: 'acme/api' })), [])).toBe(true)
    expect(isUnitMerged(unit, gov(legacy({ change_id: 5 }, { decision: 'land_change' })), null)).toBe(true)
    expect(isUnitMerged(unit, gov(legacy({ pr_number: 5, repo: 'acme/web' })), [])).toBe(false)
    expect(isUnitMerged(unit, gov(legacy({ pr_number: 5 }, { is_superseded: true })), [])).toBe(false)
    expect(isUnitMerged(unit, gov(legacy({ pr_number: 6 })), [])).toBe(false)
    expect(isUnitMerged(unit, gov(legacy({ pr_number: 5 })), [legacy({ pr_number: 5 }, { is_superseded: true })])).toBe(false)
    expect(isUnitMerged(unit, gov(legacy({ pr_number: 5 })), [legacy({}, { id: 'q', supersedes_id: legacy({}).id })])).toBe(false)
    expect(isUnitMerged(unit, { governing_trail: 'x' }, [])).toBe(false)
    expect(isUnitMerged(unit, { governing_trail: [null, 7, legacy({ pr_number: 5 }, { evidence: null })] }, [])).toBe(false)
  })
  test('canonical land_change never falls back to pr_number; other decisions never settle', () => {
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 }, { decision: 'land_change' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 }, { decision: 'publish_pr' })])).toBe(false)
  })
})
