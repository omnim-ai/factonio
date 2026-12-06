// Control plane on the Desktop UI: the Publish PR flow (fail-closed eligibility, 409 refusals that keep
// the draft, exact-SHA request bodies), the read-only investigation report viewer (plain elements and
// https links only, barrier-scrubbed), the design approval strip, panel / arena Re-evaluate and the
// Repositories harness audit drawer. The pure-helper parity block pins the scenario fixtures of the
// former Python smoke suite; broader pure contracts live in pure/*.test.ts.
import { afterAll, afterEach, beforeAll, describe, expect, test } from 'bun:test'
import type { PluginContext, UseQueryOptions } from '@hermes/plugin-sdk'
import type { Hit, HostNode, Mounted, QueryResult, RestHandler } from './harness'
import {
  byAttr, deferred, env, expandDisclosures, find, findAll, fire, get, hasCls, makeStorage, mountPage, mountPane, must, normText,
  revealCard, selectStage, text, tick, walk,
} from './harness'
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

// --- rendered sidebar fixtures --------------------------------------------------------------------

const INV = 'omnim-ai-factonio-cache-miss-spike'
const PUBT = 'omnim-ai-factonio-local-publish'
const DEST = 'omnim-ai-factonio-design-review'
const PR_URL = 'https://github.com/omnim-ai/factonio/pull/47'
const RUN_URL = 'https://github.com/omnim-ai/factonio/actions/runs/1'
const CP_CARDS = {
  cards: [
    card({ id: 't_pimpl', workstream: PUBT, phase: 'implement', status: 'done', title: '[implement] Control-plane desktop UI', local_target: { ...LT, pr_title: 'feat(desktop): control-plane actions', pr_body: 'Verified locally.' }, created_at: 100 }),
    card({ id: 't_pvd', workstream: PUBT, phase: 'verify-diff', status: 'done', verdict: 'pass', local_target: { ...LT }, panel_id: 'vp_9a1', panel_vendor: 'openai', created_at: 110 }),
    card({ id: 't_pvb', workstream: PUBT, phase: 'verify-blackbox', status: 'done', verdict: 'pass', local_target: { ...LT }, panel_id: 'vp_9a1', panel_vendor: 'google', created_at: 111 }),
    card({ id: 't_dsd', workstream: DEST, phase: 'define', status: 'done', title: '[define] Spec', created_at: 150 }),
    card({ id: 't_dsg', workstream: DEST, phase: 'design', status: 'done', title: '[design] Decision History redesign', created_at: 200 }),
    card({ id: 't_ac1', workstream: DEST, phase: 'design', status: 'done', title: '[design] Candidate', created_at: 160, arena_id: 'ar_7f2c9a10', arena_role: 'candidate', arena_slot: 'c1-anthropic', arena_vendor: 'anthropic', arena_target: 'design' }),
    card({ id: 't_inv', workstream: INV, phase: 'define', status: 'done', title: '[define] [investigate] Why do cache misses spike?', created_at: 300, workstream_mode: 'investigate' }),
  ],
  counts: {},
  arenas: [{ arena_id: 'ar_7f2c9a10', workstream: DEST, repo: 'omnim-ai/factonio', target: 'design', title: 'Decision History', status: 'judging', created_at: 100,
    candidates: [{ slot: 'c1-anthropic', vendor: 'anthropic', model: 'm', task_id: 't_ac1', status: 'done', artifact_ready: true }],
    judge: { task_id: 't_j', status: 'running', vendor: 'google', model: 'g', cross_vendor: true }, ready_for_synthesis: false, synthesized: false, canonical_artifact_exists: false, advisories: [] }],
  workstreams: { [INV]: { mode: 'investigate', read_only: true, report_path: '/home/u/.hermes/plugin-data/factonio/runs/x/investigation.md', report_exists: true } },
}
const REPORT = { ok: true, exists: true, workstream: INV, filename: 'investigation.md', updated_at: '2026-11-27T10:00:00Z', size_bytes: 262144 + 4000, truncated: true, redacted: true,
  content: `# Cache-miss spike\n\n## Findings\n- Misses follow deploys\n- See [run](${RUN_URL}) and [bad](javascript:alert(1))\n\n| metric | value |\n|---|---|\n| p95 | \`41ms\` |\n\n\`\`\`\n<script>alert(1)</script>\n\`\`\`\n\n> Root cause: cold cache\n\nSee holdout/s1.md for proof\n<img src=x onerror=alert(1)>` }
const CONSENSUS = { id: 'd_vpc_vp_9a1_pass', ts: '2026-11-25T17:00:00.000000Z', workstream: PUBT, repo_slug: 'omnim-ai-factonio', supersedes_id: null, superseded_by: [], is_superseded: false,
  phase: 'verify', actor: 'orchestrator', decision: 'verify_panel_consensus', why: 'panel', result: 'pass', evidence: { panel_id: 'vp_9a1', has_disagreement: false, disagreement_summary: null } }
const PUB_OK = { ok: true, published: true, change_id: 47, url: PR_URL, head_sha: SHA }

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
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }

interface CpRig {
  m: Mounted
  os: FakeOs
  pubBodies: unknown[]
  /** The `/publish-change` answer; swap per step. */
  pub: { impl: () => Promise<unknown> }
  /** Polled cards query keys (`refetchInterval` set). */
  polled: string[]
  /** The `/trail/decisions` answer for one posted body; swap per step. */
  decide: { impl: (body: Rec) => unknown }
}

const throwing = (msg: string) => () => Promise.reject(new Error(msg))

function cpRest(rig: Omit<CpRig, 'm'>): RestHandler {
  return (p, opts) => {
    const body = (opts?.body ?? {}) as Rec
    if (p === `/workstreams/${INV}/report`) return J(REPORT)
    if (p === '/publish-change') { rig.pubBodies.push(J(body)); return rig.pub.impl() }
    if (p === '/panels/evaluate') return throwing('404: {"detail":"panel not found"}')()
    if (p === '/arenas/evaluate') return { ok: true, arena_id: 'ar_7f2c9a10', status: 'judging' }
    if (p === '/trail/decisions') return rig.decide.impl(body)
    return { cards: [] }
  }
}

/** Mount the sidebar on the control-plane fixture, prime the spine like a user and open every disclosure. */
function mountCp(): { rig: CpRig; tree: unknown } {
  const part = { os: makeOs(), pubBodies: [] as unknown[], pub: { impl: () => Promise.resolve<unknown>(PUB_OK) }, polled: [] as string[], decide: { impl: (body: Rec): unknown => ({ ok: true, decision: { id: 'd_appr0001', decision: body['decision'], actor: 'human' } }) } }
  env.queryData = {
    cards: (opts: UseQueryOptions<unknown>) => {
      if (opts.refetchInterval) part.polled.push(opts.queryKey.join('/'))
      return ready(CP_CARDS)
    },
    trail: ready({ decisions: [CONSENSUS], summary: {} }),
  }
  const m = mountPane({ focused: 'sess_demo', rest: cpRest(part), ctx: { os: part.os } })
  let tree = m.render()
  const unitKey = String(get(must(secOf(tree, PUBT)).node, byClass('fc-sb-unit')).props['data-unit'])
  for (const stage of ['code', 'history', 'gate']) tree = selectStage(m, tree, unitKey, stage)
  return { rig: { ...part, m }, tree: expandDisclosures(m, tree, { cards: true }) }
}

afterEach(() => { env.queryData = {} })

const byClass = (c: string) => (n: HostNode): boolean => n.props['className'] === c
const secOf = (tree: unknown, t: string): Hit | null => find(tree, n => n.type === 'section' && n.props['data-workstream'] === t)
const artOf = (tree: unknown, id: string): HostNode => get(tree, n => n.type === 'article' && n.props['data-id'] === id, `card ${id}`)
const modalOf = (tree: unknown): Hit | null => find(tree, hasCls('fc-m'))
const modal = (tree: unknown): HostNode => must(modalOf(tree), 'modal').node
const action = (node: unknown, a: string): Hit => must(find(node, byAttr('data-action', a)), a)
const optNorm = (node: unknown, pred: (n: HostNode) => boolean): string | null => {
  const hit = find(node, pred)
  return hit === null ? null : normText(hit.node)
}
const optProp = (node: unknown, pred: (n: HostNode) => boolean, k: string): unknown => find(node, pred)?.node.props[k] ?? null
const isPrimary = (n: HostNode) => n.type === 'button' && hasCls('fc-btn--primary')(n)
const isDraftBox = (n: HostNode) => n.props['data-field'] === 'draft' && n.type === 'input'
const byId = (id: string) => (n: HostNode) => n.props['id'] === id
const change = (node: HostNode, target: Rec) => (node.props['onChange'] as (e: { target: Rec }) => void)({ target })
const settle = async (hit: Hit) => { await Promise.all(fire(hit).results) }

function readGo(md: HostNode) {
  const g = find(md, isPrimary)
  return g === null ? null : { text: normText(g.node), disabled: Boolean(g.node.props['disabled']), action: g.node.props['data-action'] }
}

function readFacts(md: HostNode): string[] | null {
  const f = find(md, hasCls('fc-m-facts'))
  return f === null ? null : findAll(f.node, n => n.type === 'dd').map(h => normText(h.node))
}

/** The observable modal surface: identity, facts, banners, the draft form and the primary action. */
function readModal(tree: unknown) {
  const md = modal(tree)
  return {
    id: md.props['data-modal'], role: md.props['role'], modal: md.props['aria-modal'], size: md.props['data-size'] ?? null, busy: md.props['aria-busy'] ?? null,
    title: normText(get(md, n => n.type === 'h2')),
    state: optProp(md, hasCls('fc-m-report'), 'data-state'),
    facts: readFacts(md),
    checkPills: findAll(md, n => n.props['data-check'] !== undefined && n.props['data-check'] !== null).map(h => [h.node.props['data-check'], normText(h.node)]),
    banners: findAll(md, hasCls('fc-banner')).map(h => ({ tone: h.node.props['data-tone'], role: h.node.props['role'], text: normText(h.node) })),
    titleInput: optProp(md, byId('fc-pp-title'), 'value'),
    bodyInput: optProp(md, byId('fc-pp-body'), 'value'),
    draft: optProp(md, isDraftBox, 'checked'),
    shield: optNorm(md, hasCls('fc-m-shield')),
    go: readGo(md),
    text: normText(md),
  }
}

function readMarkdown(tree: unknown) {
  const a = get(modal(tree), hasCls('fc-md'), 'markdown article')
  const tags = new Set<string>()
  walk(a, n => { tags.add(n.type) })
  return {
    tags: [...tags],
    links: findAll(a, n => n.type === 'a').map(h => ({ href: h.node.props['href'], rel: h.node.props['rel'], text: normText(h.node) })),
    text: normText(a),
    dangerous: findAll(a, n => Object.keys(n.props).some(k => /dangerously|^on(?!Click$)/i.test(k))).length,
    code: findAll(a, n => n.type === 'pre').map(h => text(h.node)),
  }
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
const holdoutStrings = (node: unknown) => allStrings(node).filter(x => /holdout/i.test(x))

/** Hostname of an http(s) URL string; [] for anything that does not parse as one. */
function webHost(s: string): string[] {
  if (!URL.canParse(s)) return []
  const u = new URL(s)
  return u.protocol === 'http:' || u.protocol === 'https:' ? [u.hostname] : []
}

// --- Publish PR -------------------------------------------------------------------------------------

const pubBtn = (tree: unknown) => action(artOf(tree, 't_pimpl'), 'publish-change')
const EDITED = { title: 'feat(desktop): control plane', body: 'Verified locally.\n\nEdited body.' }

/** Open the publish modal on t_pimpl (drawer first, like a user). */
function openPublish(rig: CpRig, tree: unknown): { tree: unknown; stopped: boolean } {
  fire(action(artOf(tree, 't_pimpl'), 'toggle-card'))
  tree = rig.m.render()
  rig.m.focusLog.length = 0
  const pf = fire(pubBtn(tree))
  return { tree: rig.m.render(), stopped: pf.stopped }
}

/** Toggle draft on and off, then edit title / body and check Draft (the edits a 409 must keep). */
function editDraft(rig: CpRig, tree: unknown): unknown {
  change(get(modal(tree), isDraftBox), { checked: true })
  tree = rig.m.render()
  change(get(modal(tree), isDraftBox), { checked: false })
  tree = rig.m.render()
  change(get(modal(tree), byId('fc-pp-title')), { value: EDITED.title })
  change(get(modal(tree), byId('fc-pp-body')), { value: EDITED.body })
  change(get(modal(tree), isDraftBox), { checked: true })
  return rig.m.render()
}

async function publishGo(rig: CpRig, tree: unknown): Promise<unknown> {
  await settle(action(modal(tree), 'publish-go'))
  return rig.m.render()
}

const drift409 = (error: string) => throwing(`409: ${JSON.stringify({ detail: { ok: false, refused: true, pushed: false, head_sha: NEW_SHA, expected_head_sha: SHA, verification: { verified: true }, error } })}`)

function readDrift(tree: unknown) {
  const b = get(modal(tree), hasCls('fc-banner'))
  const f = (k: string) => {
    const h = find(b, byAttr('data-field', k))
    return h === null ? null : { text: normText(h.node), title: h.node.props['title'] ?? null }
  }
  return { modal: readModal(tree), observed: f('observed-head'), verified: f('verified-head'), detail: f('server-detail') }
}

describe('Publish PR flow', () => {
  test('only the verified local-only card offers Publish PR; its drawer shows the local target', () => {
    const { rig, tree } = mountCp()
    expect(findAll(tree, byAttr('data-action', 'publish-change')).map(h => must(h.anc.find(a => a.type === 'article')).props['data-id'])).toEqual(['t_pimpl'])
    const btn = pubBtn(tree).node
    expect({ text: normText(btn), title: btn.props['title'], popup: btn.props['aria-haspopup'] }).toEqual({ text: 'Publish', title: 'Publish feat/x at aaaaaaaaaaaa', popup: 'dialog' })
    fire(action(artOf(tree, 't_pimpl'), 'toggle-card'))
    const dl = get(artOf(rig.m.render(), 't_pimpl'), n => n.type === 'dl')
    const rows = Object.fromEntries(findAll(dl, n => n.type === 'dd' && ['branch', 'head', 'verify', 'pr'].includes(String(n.props['data-field']))).map(h => [h.node.props['data-field'], normText(h.node)]))
    expect(rows).toEqual({ branch: 'feat/x → main', head: 'aaaaaaa', verify: 'Panel PASS · 2 vendors', pr: 'local only' })
  })

  test('the confirm dialog shows the exact verified head and focuses the title', () => {
    const { rig, tree: t0 } = mountCp()
    const { tree, stopped } = openPublish(rig, t0)
    expect(stopped).toBe(true)
    const m = readModal(tree)
    expect([m.id, m.role, m.modal, m.title]).toEqual(['fc-publish', 'dialog', 'true', 'Publish change'])
    expect(m.facts).toEqual(['omnim-ai/factonio', 'feat/x → main', 'aaaaaaaaaaaa Copy', 'Code Check Behavior Check Verification Panel'])
    expect(m.checkPills).toEqual([['code', 'Code Check'], ['behavior', 'Behavior Check'], ['panel', 'Verification Panel']])
    expect([m.titleInput, m.bodyInput, m.draft]).toEqual(['feat(desktop): control-plane actions', 'Verified locally.', false])
    // The same 12-character SHA everywhere it is shown.
    expect(m.shield).toBe('Nothing is pushed unless aaaaaaaaaaaa is still the verified head.')
    expect(m.go).toEqual({ text: 'Publish change', disabled: false, action: 'publish-go' })
    expect(rig.m.focusLog).toEqual(['fc-pp-title'])
  })

  test('409 refusals keep the edits, show verified vs observed heads, and scrub barrier server text', async () => {
    const { rig, tree: t0 } = mountCp()
    let tree = editDraft(rig, openPublish(rig, t0).tree)
    rig.pub.impl = throwing(`409: ${JSON.stringify({ detail: { ok: false, refused: true, error: `Not locally verified at ${SHA}: head drifted` } })}`)
    tree = await publishGo(rig, tree)
    const e = readModal(tree)
    expect(e.banners).toEqual([{ tone: 'bad', role: 'alert', text: `409 · Publish refused Nothing was pushed: aaaaaaaaaaaa is no longer the verified head, or its verification changed. Re-verify before publishing. Your title and body are kept. Not locally verified at ${SHA}: head drifted` }])
    // Edits survive a 409.
    expect([e.titleInput, e.bodyInput, e.draft]).toEqual([EDITED.title, EDITED.body, true])
    expect(e.go?.text).toBe('Retry publish')

    rig.pub.impl = drift409(`HEAD drifted from ${SHA} to ${NEW_SHA}; re-verify before publishing.`)
    tree = await publishGo(rig, tree)
    const dr = readDrift(tree)
    expect(dr.observed).toEqual({ text: 'b'.repeat(12), title: NEW_SHA })
    expect(dr.verified).toEqual({ text: 'a'.repeat(12), title: SHA })
    expect(dr.detail).toEqual({ text: `HEAD drifted from ${SHA} to ${NEW_SHA}; re-verify before publishing.`, title: null })
    expect(dr.modal.banners).toEqual([{ tone: 'bad', role: 'alert', text: `409 · Head drifted The branch is now at ${'b'.repeat(12)} , not the verified ${'a'.repeat(12)} . Re-verify before publishing. Your title and body are kept. HEAD drifted from ${SHA} to ${NEW_SHA}; re-verify before publishing.` }])
    expect([dr.modal.titleInput, dr.modal.bodyInput, dr.modal.draft]).toEqual([EDITED.title, EDITED.body, true])
    // The verified-head fact is unchanged.
    expect(must(dr.modal.facts?.[2]).split(' ')[0]).toBe('a'.repeat(12))
    expect(dr.modal.go?.text).toBe('Retry publish')

    rig.pub.impl = drift409('HEAD drifted; see holdout/scenario-1.md')
    tree = await publishGo(rig, tree)
    const sc = readDrift(tree)
    expect([sc.observed?.text, sc.verified?.text, sc.detail]).toEqual(['b'.repeat(12), 'a'.repeat(12), null])
    expect(JSON.stringify(sc.modal)).not.toMatch(/holdout/i)
    expect(holdoutStrings(modal(tree))).toEqual([])
  })

  test('a busy publish ignores Escape; success links the PR, invalidates caches and posts the exact-SHA body', async () => {
    const { rig, tree: t0 } = mountCp()
    let tree = editDraft(rig, openPublish(rig, t0).tree)
    for (const refusal of [throwing(`409: ${JSON.stringify({ detail: { ok: false, refused: true, error: 'head drifted' } })}`), drift409('HEAD drifted.'), drift409('see holdout/x.md')]) {
      rig.pub.impl = refusal
      tree = await publishGo(rig, tree)
    }
    const gate = deferred<unknown>()
    rig.pub.impl = () => gate.promise
    const pending = Promise.all(fire(action(modal(tree), 'publish-go')).results)
    tree = rig.m.render()
    const b = readModal(tree)
    expect([b.busy, b.go?.text, b.go?.disabled]).toEqual(['true', 'Publishing…', true])
    ;(modal(tree).props['onKeyDown'] as (e: unknown) => void)({ key: 'Escape', preventDefault: () => undefined, stopPropagation: () => undefined })
    tree = rig.m.render()
    expect(modalOf(tree)).not.toBeNull()
    gate.resolve(PUB_OK)
    await pending
    tree = rig.m.render()
    const d = readModal(tree)
    expect(d.title).toBe('Change published')
    expect(d.facts).toEqual(['github.com/omnim-ai/factonio/pull/47', 'aaaaaaaaaaaa (unchanged)', 'publish_change · actor human'])
    expect(rig.pubBodies).toHaveLength(4)
    for (const body of rig.pubBodies) {
      expect(body).toEqual({ repo: 'omnim-ai/factonio', branch: 'feat/x', expected_head_sha: SHA, title: EDITED.title, draft: true, confirmed: true, body: EDITED.body, base_branch: 'main', workstream: PUBT, card_id: 't_pimpl' })
    }
    expect(rig.m.client.invalidated).toEqual(['factonio/cards', 'factonio/trail', 'factonio/workstreams', 'factonio/workstream-cards', 'factonio/workstream-trail'])
    fire(action(modal(tree), 'open-change'))
    await tick()
    expect(rig.os.opened).toEqual([PR_URL])
    fire(action(modal(tree), 'close-modal'))
    expect(modalOf(rig.m.render())).toBeNull()
  })

  test('the published PR link goes through safeHttpsUrl: unsafe wire URLs render #<n> without an anchor', async () => {
    const unsafe = ['https://user:pass@evil.example/pull/1', 'https://github.com/o/r/pull/1?x=hold-out/case', 'https://', 'https://evil.example/a b', 'https://%68oldout.example/a']
    for (const url of [...unsafe, PR_URL]) {
      const { rig, tree: t0 } = mountCp()
      rig.pub.impl = () => Promise.resolve({ ...PUB_OK, url })
      const tree = await publishGo(rig, openPublish(rig, t0).tree)
      const links = findAll(modal(tree), byAttr('data-action', 'open-change')).map(h => h.node.props['href'])
      const row = { url, pr: readModal(tree).facts?.[0], links, leaks: allStrings(modal(tree)).filter(x => /hold-?out|evil\.example/i.test(x)) }
      expect(row).toEqual(url === PR_URL ? { url, pr: 'github.com/omnim-ai/factonio/pull/47', links: [PR_URL], leaks: [] } : { url, pr: '#47', links: [], leaks: [] })
    }
  })

  test('the published change_id is barrier-scrubbed in the banner and fallback label: holdout or non-scalar ids render #?', async () => {
    const ids: [unknown, string][] = [[47, '#47'], ['feat/x', '#feat/x'], ['holdout/case-1', '#?'], [{ toString: null }, '#?'], [-3, '#?'], [Number.NaN, '#?'], [null, '#?']]
    for (const [change_id, label] of ids) {
      const { rig, tree: t0 } = mountCp()
      rig.pub.impl = () => Promise.resolve({ ...PUB_OK, change_id, url: null })
      const tree = await publishGo(rig, openPublish(rig, t0).tree)
      const strs = allStrings(modal(tree))
      expect({ change_id, label: readModal(tree).facts?.[0], banner: strs.some(s => s.includes(`${label.slice(1)} is open`)), leaks: strs.filter(s => /hold-?out/i.test(s)) })
        .toEqual({ change_id, label, banner: true, leaks: [] })
    }
  })

  test('a GitLab merge request links from its forge-provided url; none (local forge) renders the id without a link', async () => {
    const MR = 'https://gitlab.internal:8443/grp/sub/factonio/-/merge_requests/47'
    for (const url of [MR, null]) {
      const { rig, tree: t0 } = mountCp()
      rig.pub.impl = () => Promise.resolve({ ...PUB_OK, url })
      const tree = await publishGo(rig, openPublish(rig, t0).tree)
      const links = findAll(modal(tree), byAttr('data-action', 'open-change')).map(h => h.node.props['href'])
      const hosts = [...new Set([...links.map(String), ...allStrings(modal(tree))].flatMap(webHost))]
      expect({ pr: readModal(tree).facts?.[0], links, hosts })
        .toEqual(url ? { pr: 'gitlab.internal:8443/grp/sub/factonio/-/merge_requests/47', links: [MR], hosts: ['gitlab.internal'] } : { pr: '#47', links: [], hosts: [] })
    }
  })

  test('an older host without local_target or design approval renders neither control', () => {
    env.queryData = { cards: ready({ cards: [card({ id: 't_old', workstream: 'old-ws', phase: 'implement', status: 'running', title: '[implement] old' })], counts: {} }), trail: ready({ decisions: [], summary: {} }) }
    const tree = mountPane({ focused: 'sess_demo', ctx: { os: makeOs() } }).render()
    expect({ publish: findAll(tree, byAttr('data-action', 'publish-change')).length, appr: findAll(tree, hasCls('fc-sb-appr')).length }).toEqual({ publish: 0, appr: 0 })
  })
})

// --- investigation report viewer --------------------------------------------------------------------

interface ReportRig { calls: { key: unknown; interval: unknown; fn: unknown }[]; state: Rec | null }

/** Answer the `report` query from `state` (loading while null) and record each call. */
function reportQuery(r: ReportRig) {
  return (opts: UseQueryOptions<unknown>): QueryResult => {
    r.calls.push({ key: opts.queryKey, interval: opts.refetchInterval ?? null, fn: opts.queryFn })
    return r.state ?? LOADING
  }
}

const frameReportBtn = (tree: unknown): HostNode =>
  get(get(must(secOf(tree, INV)).node, byClass('fc-sb-frame')), n => n.type === 'button' && n.props['data-action'] === 'open-report', 'Open report')

/** Open the report from the framing strip, then resolve its query through the real queryFn. */
async function openLoadedReport(rig: CpRig, tree: unknown, r: ReportRig = { calls: [], state: null }): Promise<{ loading: unknown; tree: unknown }> {
  env.queryData['report'] = reportQuery(r)
  rig.m.rests.length = 0
  const btn = frameReportBtn(tree)
  fire(must(find(tree, n => n === btn), 'report button'))
  const loading = rig.m.render()
  const fn = must(r.calls.at(-1)).fn as () => Promise<unknown>
  r.state = ready(await fn()) as Rec
  return { loading, tree: rig.m.render() }
}

describe('investigation report viewer', () => {
  test('Open report lives on the framing strip and loads through a one-shot report query', async () => {
    const { rig, tree: t0 } = mountCp()
    const btn = frameReportBtn(t0)
    expect({ text: normText(btn), cls: btn.props['className'], popup: btn.props['aria-haspopup'], title: btn.props['title'] })
      .toEqual({ text: 'Open report', cls: 'fc-sb-btn fc-sb-ghost', popup: 'dialog', title: 'Open investigation.md (read-only)' })
    const r: ReportRig = { calls: [], state: null }
    const { loading, tree } = await openLoadedReport(rig, t0, r)
    expect(readModal(loading).state).toBe('loading')
    expect(Boolean(action(modal(loading), 'copy-report').node.props['disabled'])).toBe(true)
    const last = must(r.calls.at(-1))
    expect({ key: last.key, interval: last.interval }).toEqual({ key: ['factonio', 'report', INV], interval: null })
    expect(rig.m.rests.map(x => x.path)).toEqual([`/workstreams/${INV}/report`])
    const m = readModal(tree)
    expect([m.id, m.size, m.state]).toEqual(['fc-report', 'wide', 'truncated'])
    expect(m.banners.map(b => b.text)).toEqual(['Truncated at the 256 KiB cap. The end of the report isn’t shown.', 'Redacted. Lines the information barrier restricts were withheld before display.'])
    expect(m.text).toContain('investigation.md')
    expect(m.text).not.toContain('/home/u/')
  })

  test('the report renders plain elements only: https links, raw HTML as text, holdout redacted', async () => {
    const { rig, tree: t0 } = mountCp()
    const { tree } = await openLoadedReport(rig, t0)
    const md = readMarkdown(tree)
    expect(md.dangerous).toBe(0)
    expect(md.links).toEqual([{ href: RUN_URL, rel: 'noopener noreferrer', text: 'run' }])
    for (const tag of ['h1', 'h2', 'ul', 'li', 'table', 'th', 'td', 'pre', 'code', 'blockquote', 'a']) expect(md.tags).toContain(tag)
    expect(md.tags).not.toContain('img')
    expect(md.tags).not.toContain('script')
    expect(md.code).toEqual(['<script>alert(1)</script>'])
    expect(md.text).toContain('[redacted]')
    // Raw HTML is shown as text.
    expect(md.text).toContain('<img src=x onerror=alert(1)>')
    expect(holdoutStrings(modal(tree))).toEqual([])
    fire(must(find(get(modal(tree), hasCls('fc-md')), n => n.type === 'a')))
    await tick()
    expect(rig.os.opened.slice(-1)).toEqual([RUN_URL])
  })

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

  test('Copy copies the shown Markdown source; one jargon-free read-only footer', async () => {
    const { rig, tree: t0 } = mountCp()
    let { tree } = await openLoadedReport(rig, t0)
    const copy = (t: unknown) => action(modal(t), 'copy-report').node
    expect({ text: normText(copy(tree)), disabled: Boolean(copy(tree).props['disabled']) }).toEqual({ text: 'Copy', disabled: false })
    await settle(action(modal(tree), 'copy-report'))
    tree = rig.m.render()
    expect({ text: normText(copy(tree)), tone: copy(tree).props['data-tone'] ?? null }).toEqual({ text: 'Copied', tone: 'ok' })
    const view = reportView(J(REPORT))
    const shown = must(view.exists ? view.content : null, 'report content')
    expect(rig.os.clipboard).toEqual([shown])
    expect(shown).toContain('# ')
    const foot = normText(get(modal(tree), hasCls('fc-m-f')))
    expect(foot).toBe('Read-only snapshot of investigation.md. Copied Close')
    expect(foot).not.toContain('Rendered as plain elements')
    expect(normText(get(get(modal(tree), hasCls('fc-m-ht')), n => n.type === 'p'))).not.toContain('read-only')
  })

  test('missing and error states; the card drawer Report row opens the same viewer', () => {
    const { rig, tree: t0 } = mountCp()
    const r: ReportRig = { calls: [], state: { data: { ok: true, exists: false, content: null, filename: 'investigation.md' }, isLoading: false, isError: false } }
    env.queryData['report'] = reportQuery(r)
    fire(action(must(secOf(t0, INV)).node, 'open-report'))
    let tree = rig.m.render()
    const missing = readModal(tree)
    expect(missing.state).toBe('missing')
    expect(missing.text).toContain('Report not written yet')
    fire(action(modal(tree), 'close-report'))
    tree = rig.m.render()
    r.state = { data: undefined, isLoading: false, isError: true, error: new Error('403: {"detail":"not a regular file"}'), refetch: () => undefined }
    fire(action(must(secOf(tree, INV)).node, 'open-report'))
    tree = rig.m.render()
    const err = readModal(tree)
    expect(err.state).toBe('error')
    expect(must(err.banners[0]).text).toBe('Couldn’t load the report (403). The file is not a regular file, so it was not read. Retry')
    fire(action(modal(tree), 'close-report'))
    tree = rig.m.render()
    fire(action(artOf(tree, 't_inv'), 'toggle-card'))
    tree = rig.m.render()
    const drawerBtn = must(find(artOf(tree, 't_inv'), n => n.type === 'button' && n.props['data-action'] === 'open-report'), 'drawer Report row')
    expect(normText(drawerBtn.node)).toBe('investigation.md')
    fire(drawerBtn)
    expect(readModal(rig.m.render()).id).toBe('fc-report')
  })
})

// --- design approval strip --------------------------------------------------------------------------

const apprStrip = (tree: unknown): HostNode =>
  get(get(tree, n => hasCls('fc-sb-frame-acts')(n) && n.props['data-card'] === 't_dsg', 'frame actions'), hasCls('fc-sb-appr'), 'approval strip')

describe('design approval strip', () => {
  test('only the finished design card gets the strip; revision needs a reason', () => {
    const { rig, tree: t0 } = mountCp()
    const owners = findAll(t0, hasCls('fc-sb-appr')).map(h => h.anc.find(a => hasCls('fc-sb-frame-acts')(a) || a.type === 'article')?.props['data-card'] ?? 'nested-in-card')
    expect(owners).toEqual(['t_dsg'])
    const s = apprStrip(t0)
    expect({ state: s.props['data-state'], text: normText(s) }).toEqual({ state: 'awaiting', text: 'awaiting approval Approve Design Request Revision' })
    fire(action(s, 'design-revise'))
    const tree = rig.m.render()
    expect({ text: normText(apprStrip(tree)), confirmDisabled: Boolean(action(apprStrip(tree), 'design-confirm').node.props['disabled']) })
      .toEqual({ text: 'awaiting approval What needs to change? (required) Appends an immutable human decision · request_design_revision Send revision request Cancel', confirmDisabled: true })
  })

  test('Approve confirms inline and appends an actor-free human decision', async () => {
    const { rig, tree: t0 } = mountCp()
    fire(action(apprStrip(t0), 'design-revise'))
    let tree = rig.m.render()
    fire(action(apprStrip(tree), 'design-cancel'))
    tree = rig.m.render()
    fire(action(apprStrip(tree), 'design-approve'))
    tree = rig.m.render()
    expect(normText(apprStrip(tree))).toBe('awaiting approval Note (optional) Appends an immutable human decision · approve_design Confirm approval Cancel')
    const note = get(apprStrip(tree), byAttr('data-field', 'design-note'))
    expect(note.props['placeholder']).toBe('Anything the builder should know')
    change(note, { value: 'Ship it.' })
    tree = rig.m.render()
    rig.m.rests.length = 0
    await settle(action(apprStrip(tree), 'design-confirm'))
    tree = rig.m.render()
    const s = apprStrip(tree)
    expect(s.props['data-state']).toBe('approved')
    expect(normText(s)).toBe('approved Design approved by you · just now · d_appr0001 logged to the Decision Trail')
    const bodies = rig.m.rests.filter(x => x.path === '/trail/decisions').map(x => x.opts?.body as Rec)
    expect(String(bodies[0]?.['idempotency_key'])).toMatch(/^dk_[0-9a-f-]{36}$/)
    expect(bodies).toEqual([{ decision: 'approve_design', phase: 'design', why: 'Ship it.', confirmed: true, workstream: DEST, card_id: 't_dsg', idempotency_key: bodies[0]?.['idempotency_key'] }])
    expect(rig.m.client.invalidated.slice(-1)).toEqual(['factonio/trail'])
  })
})

describe('design approval: single-flight and idempotent retries', () => {
  // Opens Request Revision with a note, ready to send.
  function revise(note: string) {
    const { rig, tree: t0 } = mountCp()
    fire(action(apprStrip(t0), 'design-revise'))
    change(get(apprStrip(rig.m.render()), byAttr('data-field', 'design-note')), { value: note })
    rig.m.rests.length = 0
    return { rig, tree: rig.m.render() }
  }
  const sent = (rig: CpRig) => rig.m.rests.filter(x => x.path === '/trail/decisions').map(x => x.opts?.body as Rec)

  test('a double click before the busy re-render posts once', async () => {
    const { rig, tree } = revise('Tighten spacing.')
    const gate = deferred<unknown>()
    rig.decide.impl = () => gate.promise
    const first = fire(action(apprStrip(tree), 'design-confirm'))
    const second = fire(action(apprStrip(tree), 'design-confirm'))
    gate.resolve({ ok: true, decision: { id: 'd_appr0002' } })
    await Promise.all([...first.results, ...second.results])
    expect(sent(rig)).toHaveLength(1)
    expect(apprStrip(rig.m.render()).props['data-state']).toBe('revising')
  })

  test('the echoed decision is kept only through the trail row filter: a malformed echo records no id', async () => {
    const recordedText = async (echo: unknown) => {
      const { rig, tree } = revise('Tighten spacing.')
      rig.decide.impl = () => Promise.resolve(echo)
      await settle(action(apprStrip(tree), 'design-confirm'))
      return normText(apprStrip(rig.m.render()))
    }
    const bare = 'revising Revision requested by you · just now'
    expect(await recordedText({ ok: true, decision: { id: 'd_appr0003', why: 'x' } })).toBe(`${bare} · d_appr0003 logged to the Decision Trail`)
    for (const echo of [{ ok: true, decision: { id: { x: 'd_obj' } } }, { ok: true, decision: { id: 7 } }, { ok: true, decision: 'd_str' }, null]) {
      expect([echo, await recordedText(echo)]).toEqual([echo, bare])
    }
  })

  test('an unchanged retry reuses its key; an edit, cancel or kind switch rotates it', async () => {
    const { rig, tree } = revise('Tighten spacing.')
    rig.decide.impl = () => Promise.reject(new Error('503: {"detail":"trail.db unreadable"}'))
    await settle(action(apprStrip(tree), 'design-confirm'))
    await settle(action(apprStrip(rig.m.render()), 'design-confirm'))
    change(get(apprStrip(rig.m.render()), byAttr('data-field', 'design-note')), { value: 'Tighten spacing more.' })
    await settle(action(apprStrip(rig.m.render()), 'design-confirm'))
    await settle(action(apprStrip(rig.m.render()), 'design-confirm'))
    fire(action(apprStrip(rig.m.render()), 'design-cancel'))
    fire(action(apprStrip(rig.m.render()), 'design-revise'))
    await settle(action(apprStrip(rig.m.render()), 'design-confirm'))
    const keys = sent(rig).map(b => String(b['idempotency_key']))
    expect(keys.map(k => /^dk_[0-9a-f-]{36}$/.test(k))).toEqual([true, true, true, true, true])
    expect([keys[0] === keys[1], keys[1] === keys[2], keys[2] === keys[3], keys[3] === keys[4]]).toEqual([true, false, true, false])
  })

  test('an older backend refusing idempotency_key (422) gets one retry without it; 409 / 5xx / network never retry', async () => {
    const OLD = '422: {"detail":"Unknown field(s): idempotency_key. Allowed fields: card_id, confirmed, decision, phase, tenant, why"}'
    const cases: [string, (b: Rec) => unknown, boolean[], string][] = [
      ['old 422', b => ('idempotency_key' in b ? Promise.reject(new Error(OLD)) : { ok: true, decision: { id: 'd_appr0003' } }), [true, false], 'revising'],
      ['409', () => Promise.reject(new Error('409: {"detail":"idempotency_key was already used for a different decision."}')), [true], 'awaiting'],
      ['other 422', () => Promise.reject(new Error('422: {"detail":"why must be at most 4000 characters."}')), [true], 'awaiting'],
      ['503', () => Promise.reject(new Error('503: {"detail":"trail.db unreadable"}')), [true], 'awaiting'],
      ['network', () => Promise.reject(new TypeError('Failed to fetch')), [true], 'awaiting'],
    ]
    for (const [name, impl, keyed, state] of cases) {
      const { rig, tree } = revise('Tighten spacing.')
      rig.decide.impl = impl
      await settle(action(apprStrip(tree), 'design-confirm'))
      const bodies = sent(rig)
      expect([name, bodies.map(b => 'idempotency_key' in b), apprStrip(rig.m.render()).props['data-state']]).toEqual([name, keyed, state])
      // The retry differs only by the dropped key.
      expect(new Set(bodies.map(({ idempotency_key: _key, ...rest }) => JSON.stringify(rest))).size).toBe(1)
    }
  })
})

// --- panel / arena Re-evaluate ----------------------------------------------------------------------

const arenaStrip = (tree: unknown): HostNode => get(must(secOf(tree, DEST)).node, hasCls('fc-sb-arena-ledger'), 'arena ledger')
const panelStrip = (tree: unknown): HostNode => get(must(secOf(tree, PUBT)).node, n => hasCls('fc-sb-panel')(n) && !hasCls('fc-sb-arena')(n), 'panel strip')
const reBtn = (strip: HostNode): Hit => action(strip, 're-evaluate')

function openStrip(m: Mounted, tree: unknown, strip: (t: unknown) => HostNode): unknown {
  if (strip(tree).props['data-open'] === 'true') return tree
  fire(action(strip(tree), 'toggle-strip'))
  return m.render()
}

const restLog = (m: Mounted) => m.rests.map(x => ({ path: x.path, body: x.opts?.body }))

describe('panel and arena Re-evaluate', () => {
  test('the arena ledger header Re-check shows a busy Checking state, then "Updated just now"', async () => {
    const { rig, tree: t0 } = mountCp()
    let tree = t0
    const btn = reBtn(arenaStrip(tree)).node
    const inHead = find(get(arenaStrip(tree), hasCls('fc-sb-ledger-head')), byAttr('data-action', 're-evaluate')) !== null
    expect({ label: btn.props['aria-label'], text: normText(btn), inHead }).toEqual({ label: 'Re-check arena', text: 'Re-check', inHead: true })
    rig.m.rests.length = 0
    const ra = fire(reBtn(arenaStrip(tree)))
    tree = rig.m.render()
    const busy = reBtn(arenaStrip(tree)).node
    expect({ text: normText(busy), disabled: Boolean(busy.props['disabled']), stopped: ra.stopped }).toEqual({ text: 'Checking', disabled: true, stopped: true })
    await Promise.all(ra.results)
    tree = rig.m.render()
    expect({ msg: normText(get(arenaStrip(tree), hasCls('fc-sb-strip-msg'))), rests: restLog(rig.m) })
      .toEqual({ msg: 'Updated just now', rests: [{ path: '/arenas/evaluate', body: { arena_id: 'ar_7f2c9a10', workstream: DEST } }] })
  })

  test('a failed panel Re-evaluate shows an inline alert with Retry; no new polled queries; no barrier strings', async () => {
    const { rig, tree: t0 } = mountCp()
    let tree = openStrip(rig.m, revealCard(rig.m, t0, 't_pvd'), panelStrip)
    rig.m.rests.length = 0
    await settle(reBtn(panelStrip(tree)))
    rig.polled.length = 0
    tree = rig.m.render()
    const msg = get(panelStrip(tree), hasCls('fc-sb-strip-msg'))
    expect({ text: normText(msg), role: msg.props['role'], retry: find(msg, byAttr('data-action', 're-evaluate-retry')) !== null, rests: restLog(rig.m) })
      .toEqual({ text: 'Evaluate failed (404: panel not found). Retry', role: 'alert', retry: true, rests: [{ path: '/panels/evaluate', body: { panel_id: 'vp_9a1', workstream: PUBT } }] })
    const keys = new Set(env.queries.map(q => String(q.key[1])))
    expect([...keys].filter(k => !['models', 'workstreams', 'trail', 'metrics-history'].includes(k))).toEqual([])
    expect([...new Set(rig.polled)]).toEqual(['factonio/workstreams/sess_demo'])
    expect(holdoutStrings(tree)).toEqual([])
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
