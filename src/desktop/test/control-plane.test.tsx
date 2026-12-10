// Control plane on the Desktop UI: the Publish PR flow (fail-closed eligibility, 409 refusals that keep
// the draft, exact-SHA request bodies), the read-only investigation report viewer (plain elements and
// https links only, barrier-scrubbed), the design approval strip, panel / arena Re-evaluate and the
// Repositories harness audit drawer. The pure-helper parity block pins the scenario fixtures of the
// former Python smoke suite; broader pure contracts live in pure/*.test.ts.
import { afterAll, afterEach, beforeAll, describe, expect, test } from 'bun:test'
import type { PluginContext } from '@hermes/plugin-sdk'
import type { Hit, HostNode, Mounted, QueryResult } from './harness'
import { byAttr, env, find, findAll, fire, get, hasCls, makeStorage, mountPage, must, normText, text, tick } from './harness'
import { stripHoldout } from '../pure/barrier'
import { trailFilterPath as trailPath } from '../pure/decisions'
import { parseInlineMarkdown, parseMarkdownBlocks, reportView, safeMarkdownHref } from '../pure/markdown'
import { publishEligibility, publishRequestBody } from '../pure/publish'
import { forgeLinks } from '../pure/forge'
import { formatHarnessAudit } from '../pure/repos'
import { matchesTrailQuery as decisionMatchesQuery, trailScanEvidence as scanEvidence } from '../pure/labels'
import {
  buildSupersessionChains, designApprovalState, foldRoutineDecisions, groupTrailRows, humanDecisionBody, isAttentionDecision,
  isRoutineDecision, summarizeTrailAudit, trailImportance, validateDecisionDraft,
} from '../pure/trail'
import type { TrailListItem } from '../types/domain'

const OMNIM = forgeLinks({ forge: 'github', repo: 'omnim-ai/factonio', url: 'https://github.com/omnim-ai/factonio' })

type Rec = Record<string, unknown>
/** JSON round-trip (Sets / Maps as arrays / objects), like the payload a host would serialize. */
const J = (v: unknown): unknown =>
  JSON.parse(JSON.stringify(v, (_k, x: unknown) => (x instanceof Set ? [...x] : x instanceof Map ? Object.fromEntries(x) : x)))

const base = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const card = (o: Rec): Rec & { id: string } => ({ ...base, id: '', ...o })
const PR42 = { repo: 'tozes/factonio', number: 42, url: 'https://github.com/tozes/factonio/pull/42' }
const SHA = 'a'.repeat(40)
const NEW_SHA = 'b'.repeat(40)
const LT = { repo: 'omnim-ai/factonio', branch: 'feat/x', base_branch: 'main', head_sha: SHA, source: 'metadata', pr_title: 'Add X', pr_body: 'Body' }

// --- pure-helper scenario parity ------------------------------------------------------------------

const row = (id: string, ts: string, o: Rec = {}): Rec & { id: string } =>
  ({ id, ts, phase: 'gate', actor: 'orchestrator', decision: 'change_gate', result: 'pass', supersedes_id: null, evidence: {}, ...o })
const ROWS = [
  row('a', '2026-11-27T17:00:00Z', { decision: 'land_change', phase: 'merge', result: 'merged' }),
  row('b', '2026-11-27T16:55:00Z'), row('c', '2026-11-27T16:50:00Z', { result: 'blocked' }), row('d', '2026-11-27T16:45:00Z'),
  row('e', '2026-11-27T16:40:00Z', { decision: 'bootstrap_verify', phase: 'verify' }),
  row('f', '2026-11-27T16:35:00Z', { actor: 'human' }),
  row('g', '2026-11-27T00:10:00Z'), row('h', '2026-11-26T23:50:00Z'),
  row('i', '2026-11-26T23:40:00Z', { result: 'proof_failed' }),
]
const foldIds = (items: readonly TrailListItem[]) =>
  items.map(x => (x.kind === 'row' ? x.d.id : `[${x.count}:${x.rows.map(y => y.id).join('')}|${x.passed}/${x.blocked}/${x.other}|${x.decision}]`))
const routine = (o: Rec) => isRoutineDecision(row('x', 'z', o) as never)
const attention = (o: Rec, id = 'x', ids?: Set<string>) => isAttentionDecision(row(id, 'z', o) as never, ids as never)

describe('control-plane pure helpers (smoke parity)', () => {
  const prevTz = process.env['TZ']
  beforeAll(() => { process.env['TZ'] = 'UTC' })
  afterAll(() => { if (prevTz === undefined) Reflect.deleteProperty(process.env, 'TZ'); else process.env['TZ'] = prevTz })

  test('routine decisions fold per day; day groups label Today / Yesterday; routine, attention and importance classify', () => {
    expect(foldIds(foldRoutineDecisions(ROWS as never))).toEqual(['a', '[3:bcd|2/1/0|change_gate]', 'e', 'f', 'g', 'h', 'i'])
    expect(foldRoutineDecisions(null)).toEqual([])
    const groups = groupTrailRows(ROWS as never, Date.parse('2026-11-27T18:00:00Z')).map(g => ({ key: g.key, label: g.label, count: g.count, items: foldIds(g.items) }))
    expect(groups).toEqual([
      { key: '2026-11-27', label: 'Today · Nov 27', count: 7, items: ['a', '[3:bcd|2/1/0|change_gate]', 'e', 'f', 'g'] },
      { key: '2026-11-26', label: 'Yesterday · Nov 26', count: 2, items: ['h', 'i'] },
    ])
    expect({
      gate: routine({}), human: routine({ actor: 'human' }), supersedes: routine({ supersedes_id: 'y' }), escape: routine({ phase: 'escape' }),
      proofFailed: routine({ result: 'proof_failed' }), blocked: routine({ result: 'blocked' }), merge: routine({ decision: 'land_change' }),
    }).toEqual({ gate: true, human: false, supersedes: false, escape: false, proofFailed: false, blocked: true, merge: false })
    const ids = new Set(['flagged'])
    expect({
      watchdog: attention({ decision: 'stall_detected', phase: 'watchdog', result: 'stalled' }),
      superseded: attention({ decision: 'x', result: 'reject', is_superseded: true }),
      audit: attention({}, 'flagged', ids),
      routineBlocked: attention({ result: 'blocked' }),
      reject: attention({ decision: 'verify', result: 'reject' }),
      pass: attention({ decision: 'verify', result: 'pass' }),
    }).toEqual({ watchdog: true, superseded: false, audit: true, routineBlocked: false, reject: true, pass: false })
    const importance = [row('x', 'z', { phase: 'escape', decision: 'escape_detected' }), row('flagged', 'z', { decision: 'land_change' }), row('x', 'z', { decision: 'override_gate', actor: 'human' }), row('x', 'z'), row('x', 'z', { decision: 'land_change' })]
    expect(importance.map(d => trailImportance(d as never, ids))).toEqual(['attention', 'attention', 'attention', 'routine', 'key'])
  })

  test('supersession chains are transitive and cycle-safe', () => {
    const chainRows = [
      row('c3', 'z', { decision: 'fix2', supersedes_id: 'c2' }), row('c2', 'z', { decision: 'fix1', supersedes_id: 'c1' }), row('c1', 'z', { decision: 'orig' }),
      row('m1', 'z', { decision: 'x', supersedes_id: 'gone' }),
      row('y1', 'z', { decision: 'x', supersedes_id: 'y2' }), row('y2', 'z', { decision: 'x', supersedes_id: 'y1' }),
    ]
    const chains = Object.fromEntries(Object.entries(buildSupersessionChains(chainRows as never)).map(([k, v]) => [k, { priors: v.priors.map(p => p.id), missing: v.missing }]))
    expect(chains).toEqual({
      c3: { priors: ['c2', 'c1'], missing: [] },
      c2: { priors: ['c1'], missing: [] },
      m1: { priors: [], missing: ['gone'] },
      y1: { priors: ['y2'], missing: [] },
      y2: { priors: ['y1'], missing: [] },
    })
  })

  test('search never matches holdout; holdout is stripped; the trail audit fails closed and scrubs findings', () => {
    const qd = { id: 'd_1', decision: 'change_gate', why: 'Flaky E2E', result: 'pass', card_id: 't_9', workstream: 'ws-a', repo_slug: 'acme', evidence: { head_sha: 'abc1234', note: 'see holdout/x.md' } }
    expect(['flaky', 'ABC1234', 't_9', 'Merge Gate check', 'holdout', 'nothing', '', 'see holdout'].map(q => decisionMatchesQuery(qd as never, q)))
      .toEqual([true, true, true, true, false, false, true, false])
    expect(J(stripHoldout({ a: 1, holdout_files: 2, b: ['ok', 'holdout/x'], c: { d: 'HOLDOUT', e: 'fine' } }))).toEqual({ a: 1, b: ['ok'], c: { e: 'fine' } })
    expect(summarizeTrailAudit(undefined, true).available).toBe(false)
    expect(summarizeTrailAudit({ decisions: [] }, undefined).available).toBe(false)
    const clean = summarizeTrailAudit({ ok: true, clean: true, findings: [], inspected: 1167 }, undefined)
    expect([clean.available, clean.clean, clean.inspected]).toEqual([true, true, 1167])
    const f = J(summarizeTrailAudit({ ok: true, findings: [
      { kind: 'gate_loosening', decision_id: 'd_1', message: 'Removed a hook' },
      { kind: 'weak_evidence', decision_id: 'd_2', message: 'Read holdout/s1.md' },
      { kind: 'bogus', decision_id: 'd_3', message: 'x' },
      { kind: 'missing_evidence', decision_id: 'holdout_d', message: 'y' },
      { kind: 'unclosed_escalation', decision_id: 'd_2', severity: 'high', message: 'Open' },
    ] }, undefined)) as { findings: Rec[]; counts: unknown; ids: unknown }
    expect(f.findings.map(x => [x['kind'], x['decisionId'], x['message'], x['severity']])).toEqual([
      ['gate_loosening', 'd_1', 'Removed a hook', 'high'],
      ['weak_evidence', 'd_2', 'weak evidence', 'medium'],
      ['unclosed_escalation', 'd_2', 'Open', 'high'],
    ])
    expect(f.counts).toEqual([['gate_loosening', 1], ['unclosed_escalation', 1], ['weak_evidence', 1]])
    expect(f.ids).toEqual(['d_1', 'd_2'])
  })

  test('evidence scan ranks delivery keys, reads fix rounds as Retry, and trail paths never carry holdout', () => {
    const ev = { tests_passed: 4, head_sha: '8f2c1a9e77', pr_number: 42, branch: 'feat/x', base_branch: 'main', patch_id: '91e4f0a2c7', note: 'n' }
    expect(scanEvidence({ id: 'p', decision: 'publish_change', evidence: ev } as never, OMNIM).top.map(p => p.key)).toEqual(['pr_number', 'branch', 'head_sha'])
    expect(scanEvidence({ id: 'p', decision: 'publish_change', evidence: { ...ev, holdout_x: 1 } } as never, OMNIM).more).toBe(3)
    const retryRow = { id: 'd_r', decision: 'spawn_fix_round', why: 'w', evidence: { pr_number: 65, fix_round: 2, max_fix_rounds: 3 } }
    expect(scanEvidence(retryRow as never, OMNIM, 5).top.map(p => [p.key, p.label ?? null, p.text, p.title])).toEqual([
      ['pr_number', null, 'PR #65', 'Open omnim-ai/factonio#65'], ['fix_round', 'retry', '2', 'fix_round 2'], ['max_fix_rounds', 'max retries', '3', 'max_fix_rounds 3'],
    ])
    expect(['retry 2', 'fix round 2', 'max retries 3', 'spawn retry', 'retries 2'].map(q => decisionMatchesQuery(retryRow as never, q))).toEqual([true, true, true, true, false])
    expect([trailPath({}), trailPath({ workstream: 'a b', limit: 250, signal: 'key', q: 'x&y' }), trailPath({ signal: 'all' }), trailPath({ workstream: 'ws', repo: 'o/r', phase: 'gate', q: 'holdout' })])
      .toEqual(['/trail?limit=200', '/trail?workstream=a%20b&limit=250&signal=key&q=x%26y', '/trail?limit=200', '/trail?workstream=ws&limit=200&repo=o%2Fr&phase=gate'])
  })

  test('human decision drafts validate fail-closed and the body drops actor and empty fields', () => {
    expect(Object.keys(validateDecisionDraft({})).sort()).toEqual(['decision', 'phase', 'why'])
    expect(Object.keys(validateDecisionDraft({ decision: 'two words', why: 'w', phase: 'gate' }))).toContain('decision')
    expect(Object.keys(validateDecisionDraft({ decision: 'x', why: 'w', phase: 'gate', workstream: '../etc' }))).toContain('workstream')
    expect(validateDecisionDraft({ decision: 'x', why: 'w', phase: 'gate', evidence: '[1]' })).toEqual({ evidence: 'Evidence must be a JSON object.' })
    expect(validateDecisionDraft({ decision: 'x', why: 'w', phase: 'gate', evidence: JSON.stringify({ a: 'x'.repeat(17000) }) })).toEqual({ evidence: 'Evidence must be 16 KiB or less.' })
    expect(validateDecisionDraft({ decision: 'override_gate', why: 'w', phase: 'retro', evidence: '{"a":1}' })).toEqual({})
    const body = humanDecisionBody({ decision: ' override_gate ', why: ' because ', phase: 'gate', result: '', repo: 'acme', workstream: '', card_id: 't_1', evidence: '{"pr_number":1}', actor: 'robot' } as never, { id: 'd_old' } as never)
    expect(J(body)).toEqual({ decision: 'override_gate', phase: 'gate', why: 'because', confirmed: true, repo: 'acme', card_id: 't_1', supersedes_id: 'd_old', evidence: { pr_number: 1 } })
  })

  test('markdown parses to plain tokens with https-only links, and the report view redacts holdout', () => {
    expect(['https://github.com/o/r/pull/1', 'http://x.test', 'javascript:alert(1)', 'JAVASCRIPT:alert(1)', 'data:text/html,x', '/etc/passwd', 'file:///etc/passwd', 'https://user:pw@x.test', 'https://x.test/holdout/a', ' https://ok.test/a '].map(safeMarkdownHref))
      .toEqual(['https://github.com/o/r/pull/1', null, null, null, null, null, null, null, null, 'https://ok.test/a'])
    const inline = J(parseInlineMarkdown('Use `code` and **bold** and *em* [ok](https://a.test/x) [bad](javascript:alert(1)) <img src=x onerror=alert(1)>')) as Rec[]
    expect(inline.slice(0, 8).map(t => t['type'])).toEqual(['text', 'code', 'text', 'strong', 'text', 'em', 'text', 'link'])
    expect(inline.filter(t => t['type'] === 'link')).toEqual([{ type: 'link', text: 'ok', href: 'https://a.test/x' }])
    expect(inline.map(t => String(t['text'])).join('')).toContain('<img src=x onerror=alert(1)>')
    const blocks = J(parseMarkdownBlocks([
      '# Cache misses', '', 'Para one', 'continues here.', '', '- item a', '- item b', '1. first', '2. second', '',
      '> quoted **text**', '', '```js', 'const x = "<script>"', '```', '', '| key | value |', '|---|:--:|', '| a | `b` |', '| c | d |', '', '---', '#### Deep', '<b>raw html</b>',
    ].join('\n'))) as Rec[]
    expect(blocks.map(b => b['type'])).toEqual(['heading', 'paragraph', 'list', 'list', 'quote', 'code', 'table', 'rule', 'heading', 'paragraph'])
    expect(blocks[1]?.['text']).toBe('Para one continues here.')
    expect(blocks[3]).toEqual({ type: 'list', ordered: true, items: ['first', 'second'] })
    expect(blocks[5]).toEqual({ type: 'code', lang: 'js', text: 'const x = "<script>"' })
    expect(blocks[6]).toEqual({ type: 'table', head: ['key', 'value'], rows: [['a', '`b`'], ['c', 'd']] })
    expect(blocks[8]?.['level']).toBe(4)
    expect(J(reportView({ ok: true, exists: false, content: null }))).toEqual({ exists: false })
    expect(J(reportView(null))).toEqual({ exists: false })
    const v = J(reportView({ ok: true, exists: true, content: '# R\nline holdout/a.md\nok', truncated: true, redacted: false, size_bytes: 300000, updated_at: '2026-11-27T10:00:00Z', filename: '/abs/path/investigation.md' })) as Rec
    expect(v['content']).toBe('# R\n[redacted]\nok')
    expect([v['truncated'], v['redacted'], v['sizeBytes']]).toEqual([true, true, 300000])
    expect(v).not.toHaveProperty('filename')
  })

  test('publish eligibility fails closed; the request body pins the exact verified head', () => {
    const impl = card({ id: 't_impl', workstream: 'ws-pub', phase: 'implement', status: 'done', title: '[implement] X', local_target: LT, created_at: 10 })
    const vd = (o: Rec = {}) => card({ id: 't_vd', workstream: 'ws-pub', phase: 'verify-diff', status: 'done', verdict: 'pass', local_target: { ...LT }, created_at: 20, ...o })
    const vb = (o: Rec = {}) => card({ id: 't_vb', workstream: 'ws-pub', phase: 'verify-blackbox', status: 'done', verdict: 'pass', local_target: { ...LT }, created_at: 21, ...o })
    const el = (c: Rec, ws: Rec[], panels: Rec[] = []) => {
      const e = publishEligibility(c as never, ws as never, panels as never)
      return { eligible: e.eligible, reason: e.reason, label: e.verification?.label ?? null }
    }
    expect(el(impl, [impl, vd(), vb()])).toEqual({ eligible: true, reason: null, label: 'Code Check PASS · Behavior Check PASS' })
    const panelPass = el(impl, [impl, vd({ panel_id: 'vp_1' }), vb({ panel_id: 'vp_1' })], [{ id: 'vp_1', consensus: 'pass', vendors: ['openai', 'google'], lanes: [] }])
    expect(panelPass).toEqual({ eligible: true, reason: null, label: 'Panel PASS · 2 vendors' })
    const refused: [string, ReturnType<typeof el>][] = [
      ['no-local-target', el({ ...impl, local_target: null }, [])],
      ['has-pr', el({ ...impl, pr: PR42 }, [impl, vd(), vb()])],
      ['verify-card', el(vd(), [impl, vd(), vb()])],
      ['invalid-target', el({ ...impl, local_target: { ...LT, head_sha: 'abc1234' } }, [])],
      ['unknown-repo', el({ ...impl, local_target: { ...LT, repo: null } }, [])],
      ['unverified', el(impl, [impl, vd()])],
      ['unverified', el(impl, [impl, vd(), vb({ verdict: 'reject' })])],
      ['unverified', el(impl, [impl, vd({ local_target: { ...LT, head_sha: NEW_SHA } }), vb()])],
      ['unverified', el(impl, [impl, vd(), vb({ status: 'running', verdict: null })])],
      ['unverified', el(impl, [impl, vd({ panel_id: 'vp_1' })], [{ id: 'vp_1', consensus: 'pending', vendors: [], lanes: [] }])],
    ]
    for (const [reason, got] of refused) expect([got.eligible, got.reason]).toEqual([false, reason])
    expect(el(impl, [impl, vd(), vb({ verdict: 'reject' })]).label).toBe('rejected')
    const body = J(publishRequestBody({ repo: 'omnim-ai/factonio', branch: 'feat/x', base_branch: 'main', head_sha: SHA } as never, { title: ' T ', body: '', draft: true }, { id: 't_impl', workstream: 'ws-pub' } as never))
    expect(body).toEqual({ repo: 'omnim-ai/factonio', branch: 'feat/x', expected_head_sha: SHA, title: 'T', draft: true, confirmed: true, base_branch: 'main', workstream: 'ws-pub', card_id: 't_impl' })
    expect(body).not.toHaveProperty('body_file')
    expect(body).not.toHaveProperty('remote')
  })

  test('the harness audit view model fails closed and never shows the repo path or holdout', () => {
    const st = J(formatHarnessAudit({ ok: true, repo_path: '/home/u/dev/x', severity: 'stale', mode: 'advisory', drifted: true, drift_classification: { classification: 'harness_gap' },
      uncovered_changed_files: ['desktop/plugin.js', 'holdout/s.md'], visual_baseline_changes: ['docs/images/dashboard.png'], stale_invariants: [{ name: 'skill-bloat', changed_files: ['skills/a/SKILL.md'] }],
      gate_loosening: { checked: true, loosened: true, findings: [{ message: 'Required hook desktop-syntax removed' }] }, manifest_errors: [], recommendations: ['Run hermes factonio harness sync', 'Run hermes factonio harness sync'] })) as Rec
    expect([st['severity'], st['tone'], st['mode'], st['classification'], st['classTone']]).toEqual(['stale', 'warn', 'advisory', 'harness_gap', 'bad'])
    expect(st['driftedFiles']).toEqual(['desktop/plugin.js', 'docs/images/dashboard.png'])
    expect(st['staleInvariants']).toEqual(['skill-bloat — skills/a/SKILL.md'])
    expect(st['gateLoosening']).toEqual(['Required hook desktop-syntax removed'])
    expect(st['recommendations']).toEqual(['Run hermes factonio harness sync'])
    expect(JSON.stringify(st)).not.toContain('/home/u/dev/x')
    const clean = formatHarnessAudit({ ok: true, severity: 'clean', mode: 'enforced', drifted: false, drift_classification: { classification: 'clean' }, head_commit: '9c4e1a2f60', gate_loosening: { checked: true, loosened: false, findings: [] } })
    expect([clean.severity, clean.tone, clean.head]).toEqual(['clean', 'ok', '9c4e1a2'])
    const missing = formatHarnessAudit({ ok: false, present: false, severity: 'missing', manifest_errors: ['.factonio/harness.json missing'] })
    expect([missing.severity, missing.tone, missing.mode, missing.manifestErrors]).toEqual(['missing', 'bad', 'absent', ['.factonio/harness.json missing']])
    const junk = formatHarnessAudit(null)
    // An unknown payload never reads as clean.
    expect([junk.severity, junk.classification]).toEqual(['unknown', 'unknown'])
  })

  test('design approval state: only finished, non-candidate design cards; the newest active row decides', () => {
    const des = card({ id: 't_des', workstream: 'ws-d', phase: 'design', status: 'done', title: '[design] Previews', created_at: 50 })
    const appr = (decision: string, o: Rec = {}) => ({ id: `d_${decision}`, ts: '2026-11-27T10:00:00Z', workstream: 'ws-d', phase: 'design', card_id: 't_des', decision, actor: 'human', is_superseded: false, ...o })
    const state = (c: Rec, ws: Rec[], rows: Rec[]) => designApprovalState(c as never, ws as never, rows as never)
    expect({
      awaiting: state(des, [des], []),
      running: state({ ...des, status: 'running' }, [des], []),
      approved: state(des, [des], [appr('approve_design')]),
      revising: state(des, [des], [appr('approve_design', { ts: '2026-11-27T09:00:00Z' }), appr('request_design_revision')]),
      supersededRevision: state(des, [des], [appr('request_design_revision', { is_superseded: true })]),
      implementExists: state(des, [des, card({ id: 't_i', phase: 'implement', status: 'running', created_at: 60 })], []),
      candidate: state({ ...des, arena_role: 'candidate' }, [des], []),
      notDesign: state({ ...des, phase: 'define' }, [des], []),
    }).toEqual({ awaiting: 'awaiting', running: null, approved: 'approved', revising: 'revising', supersededRevision: 'awaiting', implementExists: null, candidate: null, notDesign: null })
  })
})

interface FakeOs { opened: string[]; clipboard: string[]; openExternal(u: string): Promise<boolean>; writeClipboard(t: string): Promise<boolean> }
function makeOs(): FakeOs {
  const os: FakeOs = {
    opened: [], clipboard: [],
    openExternal: u => { os.opened.push(u); return Promise.resolve(true) },
    writeClipboard: t => { os.clipboard.push(t); return Promise.resolve(true) },
  }
  return os
}

const ready = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })

const throwing = (msg: string) => () => Promise.reject(new Error(msg))

afterEach(() => { env.queryData = {} })
const action = (node: unknown, a: string): Hit => must(find(node, byAttr('data-action', a)), a)
const optNorm = (node: unknown, pred: (n: HostNode) => boolean): string | null => {
  const hit = find(node, pred)
  return hit === null ? null : normText(hit.node)
}

function propStrings(props: Rec, out: string[]): void {
  for (const [k, v] of Object.entries(props)) {
    if (k === 'children' || k === 'style') continue
    if (typeof v === 'string') out.push(v)
    else if (typeof v === 'object' && v !== null && !Array.isArray(v)) out.push(JSON.stringify(v))
  }
}

/** Every string reachable in a rendered tree: text and every string / object prop. */
function allStrings(node: unknown, out: string[] = []): string[] {
  if (Array.isArray(node)) for (const n of node) allStrings(n, out)
  else if (typeof node === 'string' || typeof node === 'number') out.push(String(node))
  else if (typeof node === 'object' && node !== null) {
    propStrings((node as HostNode).props, out)
    allStrings((node as HostNode).props['children'], out)
  }
  return out
}

describe('investigation report viewer', () => {

  test('openExternalUrl opens only barrier-clean https URLs (normalized); unsafe ones reach neither the OS nor window.open', async () => {
    // Loaded lazily: ../api/host pulls in 'react', which ./harness mocks only once it has been evaluated.
    const { openExternalUrl } = await import('../api/host')
    const os = makeOs()
    const opens: unknown[] = []
    const g = globalThis as { window?: unknown }
    const saved = g.window
    g.window = { open: (u: unknown) => { opens.push(u) } }
    try {
      const ctx = { os } as unknown as PluginContext
      const unsafe = ['javascript:alert(1)', 'http://x.test/a', 'file:///etc/passwd', 'data:text/html,x', 'https://u:p@x.test/', 'https://u@x.test/', 'https://x.test/hold-out/a', ' https://x.test']
      for (const u of unsafe) openExternalUrl(ctx, u)
      openExternalUrl({} as PluginContext, 'javascript:alert(1)')
      openExternalUrl(ctx, 'HTTPS://X.test')
      await tick()
      await tick()
      expect([os.opened, opens]).toEqual([['https://x.test/'], []])
    } finally { g.window = saved }
  })
})

// --- repo harness audit drawer ----------------------------------------------------------------------

const REPO_DEFAULTS = { merge_policy: 'auto', publish_policy: 'ask', max_retries: 3, design_provider: 'hermes', design_approval: 'ask' }
const REPOS = [
  { slug: 'tozes-factonio', repo: 'tozes/factonio', forge: 'github', host: null, url: 'https://github.com/tozes/factonio', path: '/home/tozes/dev/factonio', default_branch: 'main', merge_policy: 'auto', publish_policy: 'auto', max_retries: 3, design_provider: null, design_approval: null, effective_design_provider: 'hermes', effective_design_approval: 'ask', resolved_design_provider: 'hermes', has_required_checks: false, models: {}, generated_rebuild_command: null },
  { slug: 'acme-web-dashboard', repo: 'acme/web-dashboard', forge: 'github', host: null, url: 'https://github.com/acme/web-dashboard', path: '/home/tozes/workspace/projects/acme-web-dashboard', default_branch: 'develop', merge_policy: 'ask', publish_policy: 'ask', max_retries: 5, design_provider: 'hermes', design_approval: 'auto', effective_design_provider: 'hermes', effective_design_approval: 'auto', resolved_design_provider: 'hermes', has_required_checks: true, models: {}, generated_rebuild_command: ['bun', 'run', 'build:desktop'] },
  { slug: 'acme-cli-tools', repo: 'acme/cli-tools', forge: 'github', host: null, url: 'https://github.com/acme/cli-tools', path: '/home/tozes/workspace/acme-cli-tools', default_branch: 'release/v2', merge_policy: 'auto', publish_policy: 'auto', max_retries: 2, design_provider: 'off', design_approval: null, effective_design_provider: 'off', effective_design_approval: 'ask', resolved_design_provider: 'off', has_required_checks: false, models: {} },
]
const STALE = { ok: true, repo: 'tozes/factonio', repo_path: '/home/tozes/dev/factonio', severity: 'stale', mode: 'advisory', drifted: true, drift_classification: { classification: 'harness_gap' },
  uncovered_changed_files: ['desktop/plugin.js'], stale_invariants: ['skill-bloat'], gate_loosening: { checked: true, loosened: false, findings: [] }, manifest_errors: [], recommendations: ['Run `hermes factonio harness sync`.'], head_commit: '9c4e1a2f60' }

const reposTable = (tree: unknown): HostNode => get(tree, n => n.type === 'table' && String(n.props['className']).includes('fc-repos'), 'repos table')
const reposSection = (tree: unknown): HostNode => get(tree, hasCls('fc-repos-sec'), 'repos section')
const repoPanels = (tree: unknown): Hit[] => findAll(reposSection(tree), hasCls('fc-repo-panel'))
const auditBtn = (tree: unknown, repo: string): HostNode => get(reposTable(tree), n => n.type === 'button' && n.props['aria-label'] === `Audit harness for ${repo}`, `audit ${repo}`)
const repoRow = (tree: unknown, slug: string): HostNode => get(reposTable(tree), n => n.type === 'tr' && n.props['data-slug'] === slug && !hasCls('fc-au-row')(n))
const drawerOf = (tree: unknown, slug: string): HostNode | null => repoPanels(tree).find(h => hasCls('fc-au-panel')(h.node) && h.node.props['data-slug'] === slug)?.node ?? null
const clickNode = (tree: unknown, node: HostNode) => fire(must(find(tree, n => n === node)))

function flatChildren(node: unknown, out: unknown[] = []): unknown[] {
  if (Array.isArray(node)) for (const n of node) flatChildren(n, out)
  else out.push(node)
  return out
}

/** Where a Repositories panel sits: never inside the scroll container, always a direct section child. */
function panelPlacement(tree: unknown, node: HostNode) {
  const sec = reposSection(tree)
  const head = get(node, hasCls('fc-repo-panel-h'))
  return {
    inScroll: find(get(sec, hasCls('fc-repos-scroll')), x => x === node) !== null,
    sectionChild: flatChildren(sec.props['children']).includes(node),
    kind: text(get(head, hasCls('fc-repo-panel-k'))).trim(),
    repo: text(get(head, hasCls('fc-repo-panel-t'))).trim(),
    cls: node.props['className'],
  }
}

const CHIP_SKIP = ['audit-note', 'audit-pass', 'panel-repo']
const isChip = (n: HostNode) => Boolean(n.props['data-field']) && !CHIP_SKIP.includes(String(n.props['data-field']))

function readSections(box: HostNode) {
  return Object.fromEntries(findAll(box, n => n.type === 'section').map(h => [h.node.props['data-section'], {
    title: normText(get(h.node, n => n.type === 'h4')),
    items: findAll(h.node, n => n.type === 'li').map(x => normText(x.node)),
  }]))
}

function readAudit(tree: unknown, slug: string) {
  const d = must(drawerOf(tree, slug), `audit drawer ${slug}`)
  const box = get(d, hasCls('fc-au'))
  return {
    placement: panelPlacement(tree, d), status: box.props['data-status'], id: box.props['id'], label: box.props['aria-label'],
    landmark: { role: box.props['role'], head: find(box, hasCls('fc-repo-panel-h')) !== null, repo: normText(get(box, hasCls('fc-repo-panel-t'))), kind: normText(get(box, hasCls('fc-repo-panel-k'))) },
    chips: findAll(box, isChip).map(h => [h.node.props['data-field'], normText(h.node), h.node.props['data-tone'] ?? null]),
    pass: optNorm(box, byAttr('data-field', 'audit-pass')),
    codes: findAll(box, n => n.type === 'li').flatMap(li => findAll(li.node, n => n.type === 'code').map(c => normText(c.node))),
    copies: findAll(box, byAttr('data-action', 'copy-command')).map(b => [b.node.props['aria-label'], normText(b.node)]),
    sections: readSections(box),
    banner: optNorm(box, hasCls('fc-banner')),
    text: normText(box),
  }
}

function rowOrder(tree: unknown): string[] {
  const tbody = get(reposTable(tree), n => n.type === 'tbody')
  return [
    ...findAll(tbody, n => n.type === 'tr').map(h => `row:${String(h.node.props['data-slug'])}`),
    ...repoPanels(tree).map(h => `${String(h.node.props['data-panel'])}:${String(h.node.props['data-slug'])}`),
  ]
}

function mountRepos(release: { fn: () => void }): Mounted {
  env.queryData = { repos: ready({ repos: REPOS, defaults: REPO_DEFAULTS }), trail: ready({ decisions: [], summary: {} }) }
  return mountPage('repositories', {
    storage: makeStorage(),
    rest: p => {
      if (p === '/repos/tozes-factonio/harness/audit') return new Promise(res => { release.fn = () => { res(J(STALE)) } })
      if (p === '/repos/acme-cli-tools/harness/audit') return throwing('409: {"detail":"Local checkout missing"}')()
      return { ok: true }
    },
  })
}

describe('repository harness audit drawer', () => {
  test('the Harness column opens a read-only, busy audit landmark below the table', () => {
    const m = mountRepos({ fn: () => undefined })
    let tree = m.render()
    expect(findAll(reposTable(tree), n => n.type === 'th').map(h => normText(h.node)).slice(-1)).toEqual(['Harness and actions'])
    const acts = findAll(repoRow(tree, 'tozes-factonio'), n => n.type === 'td' && hasCls('fc-act')(n)).map(h => findAll(h.node, n => n.type === 'button').map(b => b.node.props['data-action']))
    expect(acts).toEqual([['audit-repo', 'edit-repo']])
    expect(find(tree, byAttr('data-field', 'audit-note'))).toBeNull()
    clickNode(tree, auditBtn(tree, 'tozes/factonio'))
    tree = m.render()
    const d = readAudit(tree, 'tozes-factonio')
    expect(d.placement).toEqual({ inScroll: false, sectionChild: true, kind: 'Harness audit', repo: 'tozes/factonio', cls: 'fc-repo-panel fc-au-panel' })
    expect(d.status).toBe('busy')
    // The role="region" landmark (aria-controls target) itself carries the repository identity header.
    expect(d.landmark).toEqual({ role: 'region', head: true, repo: 'tozes/factonio', kind: 'Harness audit' })
    expect(d.text).toContain('read-only, no repository files touched')
    const btn = auditBtn(tree, 'tozes/factonio')
    expect({ disabled: Boolean(btn.props['disabled']), expanded: btn.props['aria-expanded'], controls: btn.props['aria-controls'] })
      .toEqual({ disabled: true, expanded: 'true', controls: 'fc-repo-au-tozes-factonio' })
    expect(repoRow(tree, 'tozes-factonio').props['data-audit']).toBe('true')
  })

  test('a stale result humanizes codes, collapses zero categories and renders commands as code + Copy', async () => {
    const release = { fn: () => undefined as void }
    const m = mountRepos(release)
    let tree = m.render()
    clickNode(tree, auditBtn(tree, 'tozes/factonio'))
    m.render()
    release.fn()
    await tick()
    await tick()
    tree = m.render()
    const st = readAudit(tree, 'tozes-factonio')
    expect([st.status, st.id, st.label]).toEqual(['done', 'fc-repo-au-tozes-factonio', 'Harness audit result for tozes/factonio'])
    expect(st.chips).toEqual([['severity', 'Stale', 'warn'], ['mode', 'Mode Advisory', null], ['drift', 'Drift Harness gap', 'bad']])
    expect(st.text).not.toContain('harness_gap')
    expect(st.text).not.toContain('harness_audit')
    expect(st.text).toContain('Audited just now · logged to the Decision Trail')
    expect(st.sections['drifted']).toEqual({ title: 'Drifted files · 1', items: ['desktop/plugin.js'] })
    expect(st.sections['stale']?.items).toEqual(['skill-bloat'])
    // Zero-count categories collapse into one pass strip instead of `None` cards.
    expect(st.sections).not.toHaveProperty('gate')
    expect(st.sections).not.toHaveProperty('manifest')
    expect(st.pass).toBe('No gate loosening · No manifest errors')
    expect(st.text).not.toContain('None')
    // Inline backtick commands render as <code> + Copy, never literal backticks.
    expect(st.sections['recs']).toEqual({ title: 'Recommendations · 1', items: ['Run hermes factonio harness sync Copy .'] })
    expect(st.codes).toEqual(['hermes factonio harness sync'])
    expect(st.copies).toEqual([['Copy hermes factonio harness sync', 'Copy']])
    expect(st.text).not.toContain('`')
    const drawer = must(drawerOf(tree, 'tozes-factonio'))
    // The read-only note describes the committed-state comparison, never `.git/index`.
    expect(normText(get(drawer, byAttr('data-field', 'audit-note')))).toBe('Read-only. Compares .factonio/ against the committed repository state without modifying any files.')
    expect(findAll(drawer, n => n.type === 'button').map(b => b.node.props['data-action'])).toEqual(['re-audit', 'close-audit', 'copy-command'])
    expect(m.rests.map(x => ({ path: x.path, method: x.opts?.method, body: x.opts?.body }))).toEqual([{ path: '/repos/tozes-factonio/harness/audit', method: 'POST', body: {} }])
    expect(m.client.invalidated).toContain('factonio/repos')
    expect(m.client.invalidated).toContain('factonio/trail')
    // repo_path is never rendered.
    expect(allStrings(drawer).filter(x => x.includes('/home/tozes'))).toEqual([])
  })

  test('a refused audit shows an error banner; panels follow the table in repository order; Close collapses', async () => {
    const release = { fn: () => undefined as void }
    const m = mountRepos(release)
    let tree = m.render()
    clickNode(tree, auditBtn(tree, 'tozes/factonio'))
    m.render()
    release.fn()
    await tick()
    await tick()
    tree = m.render()
    clickNode(tree, auditBtn(tree, 'acme/cli-tools'))
    await tick()
    await tick()
    tree = m.render()
    const missing = readAudit(tree, 'acme-cli-tools')
    expect(missing.status).toBe('error')
    expect(missing.banner).toContain('409 · Local checkout missing.')
    expect(rowOrder(tree)).toEqual(['row:tozes-factonio', 'row:acme-web-dashboard', 'row:acme-cli-tools', 'audit:tozes-factonio', 'audit:acme-cli-tools'])
    fire(action(must(drawerOf(tree, 'tozes-factonio')), 'close-audit'))
    tree = m.render()
    expect({ drawer: drawerOf(tree, 'tozes-factonio') !== null, expanded: auditBtn(tree, 'tozes/factonio').props['aria-expanded'] }).toEqual({ drawer: false, expanded: 'false' })
  })
})
