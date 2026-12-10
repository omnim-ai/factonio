// Workstream modes and Arena on the Desktop UI: workstream modes (perf / refactor / investigate + read-only report),
// the `/arena` strip, arena card tags and drawer rows, Decision Trail evidence pills, the
// Repositories harness badge, older backends without `workstreams` / `arenas`, a sidebar that
// never renders private-barrier text, and the 12-phase Decision Trail bar with its result tones.
import { describe, expect, test } from 'bun:test'
import type { HostNode, Mounted } from './harness'
import { env, find, findAll, fire, hasCls, mountPage, must, normText } from './harness'
import { computeWorkstreamArenas, workstreamMode } from '../pure/panels'
import { summarizeHarnessBadge } from '../pure/repos'
import { type ForgeLinks, forgeLinks } from '../pure/forge'
import { evidencePills } from '../pure/trail'

type Rec = Record<string, unknown>
const J = (v: unknown): unknown => JSON.parse(JSON.stringify(v))
const BARRIER = /holdout/i

// --- tree readers ---------------------------------------------------------------------------------

const isHostNode = (v: unknown): v is HostNode => typeof v === 'object' && v !== null && !Array.isArray(v) && 'props' in v
const classOf = (n: unknown): string => (isHostNode(n) ? String(n.props['className'] ?? '') : '')
const kidsOf = (n: HostNode): unknown[] => {
  const c = n.props['children']
  return (Array.isArray(c) ? c : [c]).filter(Boolean)
}
const childClasses = (n: HostNode): string[] => kidsOf(n).map(classOf)
const within = (n: HostNode, pred: (x: HostNode) => boolean, what: string): HostNode => must(find(n, pred), what).node
const opt = (v: unknown): unknown => v ?? null

const ICON_SIG: readonly (readonly [string, string])[] = [
  ['attention', 'M6 1.6 10.8 10H1.2z'], ['check', 'M2.5 6.3 5 8.7l4.5-5.2'], ['x', 'M3.5 3.5l5 5M8.5 3.5l-5 5'],
  ['queued', 'M6 3.6V6l1.6 1.1'], ['trend', 'M1.8 8.6l2.7-2.7 1.9 1.9 3.8-3.8'], ['retry', 'M9.6 5.2A3.8 3.8 0 1 0 9 8'],
  ['eye', 'M1.2 6S3 2.8 6 2.8 10.8 6 10.8 6 9 9.2 6 9.2 1.2 6 1.2 6z'], ['arena', 'M1.8 2.6 5 6 1.8 9.4'],
  ['shieldOk', 'M4.4 6.1 5.5 7.2 7.6 4.9'], ['shield', 'M6 1.5 9.8 3v3c0 2.2-1.6 3.8-3.8 4.5C3.8 9.8 2.2 8.2 2.2 6V3z'],
  ['doc', 'M3 1.6h4l2 2v6.8H3z'],
]

function circleIcon(kids: readonly HostNode[]): string {
  const circle = kids.find(k => k.type === 'circle')
  if (circle?.props['strokeDasharray'] === '15 11') return 'spin'
  if (circle !== undefined && kids.length === 1 && circle.props['r'] === 4.2) return 'pending'
  return 'other'
}

/** The named glyph inside `node` (matched by its path signature), or null without an svg. */
function iconOf(node: HostNode): string | null {
  const svg = node.type === 'svg' ? node : find(node, n => n.type === 'svg')?.node
  if (svg === undefined) return null
  const kids = kidsOf(svg).filter(isHostNode)
  const ds = kids.map(k => k.props['d'])
  for (const [name, d] of ICON_SIG) if (ds.includes(d)) return name
  return circleIcon(kids)
}

function propStrings(props: Rec, out: string[]): void {
  for (const [k, v] of Object.entries(props)) {
    if (k === 'children') continue
    if (typeof v === 'string') out.push(v)
    else if (typeof v === 'object' && v !== null && !Array.isArray(v) && k !== 'style') out.push(JSON.stringify(v))
  }
}

/** Every string reachable in a rendered tree: text and every string prop (titles, aria labels, hrefs). */
function allStrings(node: unknown, out: string[] = []): string[] {
  if (typeof node === 'string' || typeof node === 'number') out.push(String(node))
  else if (Array.isArray(node)) for (const n of node) allStrings(n, out)
  else if (isHostNode(node)) {
    propStrings(node.props, out)
    allStrings(node.props['children'], out)
  }
  return out
}
const barrierStrings = (tree: unknown): string[] => allStrings(tree).filter(s => BARRIER.test(s))

const ready = (data: unknown) => ({ data, isLoading: false, isError: false })

// --- fixtures -------------------------------------------------------------------------------------

const TN = 'omnim-ai-factonio-wave-5-ui'
const PERF = 'omnim-ai-factonio-wave-5-desktop-ui'
const INV = 'omnim-ai-factonio-cache-miss-spike'
const GH = 'omnim-ai/factonio'
const GH_LINKS = forgeLinks({ forge: 'github', repo: GH, url: `https://github.com/${GH}` })
const NO_MODE = { mode: null, readOnly: false, reportName: null, reportExists: false }

const cand = (slot: string, vendor: string, status: string, isReady: boolean): Rec =>
  ({ slot, vendor, model: `${vendor}/m`, task_id: `t_${slot}`, status, artifact_ready: isReady })
const arena = (o: Rec = {}): Rec => ({
  arena_id: 'ar_7f2c9a10', workstream: TN, repo: GH, target: 'design', title: 'Sidebar layout', status: 'judging', created_at: 100,
  candidates: [cand('c1-anthropic', 'anthropic', 'done', true), cand('c2-openai', 'openai', 'done', true)],
  judge: { task_id: 't_judge', status: 'running', vendor: 'google', model: 'google/gemini', cross_vendor: true },
  ready_for_synthesis: true, synthesized: false, canonical_artifact_exists: false, advisories: [], ...o,
})
const tagged = (id: string, role: string, extra: Rec): Rec =>
  ({ id, workstream: TN, status: 'done', created_at: 10, arena_id: 'ar_legacy01', arena_role: role, arena_target: 'define', ...extra })
const startRow = (workstream: string, m: string, readOnly: boolean, ts: string) =>
  ({ id: `d_sw_${m}`, ts, workstream, decision: 'start_workstream', phase: 'define', evidence: { mode: m, read_only: readOnly } })
const mode = (ws: unknown, cards: unknown = [], rows: unknown = [], workstream = TN) => workstreamMode(workstream, ws, cards as never, rows as never)
const api = (o: Rec) => ({ [TN]: o })

// --- pure workstream-mode helpers ----------------------------------------------------------------------

describe('workstreamMode', () => {
  test('resolves the API mode and renders report_path as a basename (POSIX or Windows) for investigations only', () => {
    expect(mode(api({ mode: 'perf', read_only: false, report_path: null, report_exists: false }))).toEqual({ mode: 'perf', readOnly: false, reportName: null, reportExists: false })
    expect(mode(api({ mode: 'investigate', read_only: true, report_path: '/home/u/.hermes/plugin-data/factonio/runs/x/investigation.md', report_exists: true })))
      .toEqual({ mode: 'investigate', readOnly: true, reportName: 'investigation.md', reportExists: true })
    expect(mode(api({ mode: 'investigate', read_only: true, report_path: 'C:\\runs\\x\\report.md', report_exists: false })).reportName).toBe('report.md')
    expect(mode(api({ mode: 'investigate', read_only: true, report_path: '/runs/x/holdout/investigation.md', report_exists: true })).reportName).toBeNull()
    const refactor = mode(api({ mode: 'refactor', read_only: false, report_path: '/runs/x/investigation.md', report_exists: true }))
    expect([refactor.reportName, refactor.reportExists]).toEqual([null, false])
  })

  test('falls back from a null API mode to the newest card workstream_mode, then the newest start_workstream row', () => {
    expect(mode(api({ mode: null, read_only: false, report_path: null, report_exists: false }), [{ id: 't1', workstream_mode: 'refactor', created_at: 5 }]).mode).toBe('refactor')
    expect(mode(undefined, [{ id: 't1', workstream_mode: 'bug', created_at: 1 }, { id: 't2', workstream_mode: 'perf', created_at: 9 }, { id: 't3', created_at: 20 }]).mode).toBe('perf')
    const trail = mode(undefined, [{ id: 't1', created_at: 1 }], [startRow(TN, 'refactor', false, '2026-11-01T10:00:00Z'), startRow(TN, 'investigate', false, '2026-11-02T10:00:00Z')])
    expect([trail.mode, trail.readOnly]).toEqual(['investigate', true])
  })

  test('other workstreams, unknown modes, missing inputs and an empty workstream resolve no mode', () => {
    expect(mode(undefined, [], [startRow('other-workstream', 'perf', false, '2026-11-01T10:00:00Z')])).toEqual(NO_MODE)
    expect(mode(api({ mode: 'chaos' }), [{ id: 't', workstream_mode: 'zzz' }])).toEqual(NO_MODE)
    expect(mode(undefined, undefined, undefined)).toEqual(NO_MODE)
    expect(mode({ '': { mode: 'perf' } }, [], [], '')).toEqual(NO_MODE)
  })
})

describe('computeWorkstreamArenas', () => {
  const arenas = (workstream: string, cards: unknown, apiArenas: unknown) => J(computeWorkstreamArenas(workstream, cards as never, apiArenas)) as Rec[]

  test('keeps workstream-scoped API arenas in API order; an explicit (even empty) API list wins over card tags', () => {
    const a = arenas(TN, [], [arena({ arena_id: 'ar_new', created_at: 200 }), arena({ arena_id: 'ar_other', workstream: 'someone-else' }), arena({ arena_id: 'ar_old', created_at: 100 })])
    expect(a.map(x => x['arena_id'])).toEqual(['ar_new', 'ar_old'])
    expect(must(a[0])['legacy']).toBe(false)
    expect(arenas(TN, [tagged('t_a', 'candidate', { arena_vendor: 'openai' })], [])).toEqual([])
    expect(arenas('', [], [arena({ workstream: '' })])).toEqual([])
  })

  test('sanitizes API arenas: barrier ids, titles, advisories, vendors and junk entries are dropped', () => {
    const san = arenas(TN, [], [arena({
      title: 'Read holdout/s1.md', advisories: ['see holdout/s2.md', 'Judge waiting on c2-openai'],
      candidates: [{ slot: 'c1', vendor: 'anthropic', model: { nested: true }, task_id: 7, status: 'done', artifact_ready: 'yes', holdout_files: 3 }],
      judge: { task_id: 't_j', status: 'running', vendor: 'HOLDOUT-vendor', model: null, cross_vendor: 'true' },
    }), arena({ arena_id: 'ar_holdout_x' }), { workstream: TN }, null, 'junk'])
    expect(san.map(x => x['arena_id'])).toEqual(['ar_7f2c9a10'])
    const s = must(san[0])
    expect(s['title']).toBeNull()
    expect(s['advisories']).toEqual(['Judge waiting on c2-openai'])
    expect(s['candidates']).toEqual([{ slot: 'c1', vendor: 'anthropic', model: null, task_id: null, status: 'done', artifact_ready: null }])
    // The "true" string is not a bool.
    expect((s['judge'] as Rec)['cross_vendor']).toBeNull()
    expect((s['judge'] as Rec)['vendor']).toBeNull()
    expect(JSON.stringify(san)).not.toMatch(BARRIER)
  })

  test('older backends rebuild one legacy arena from card tags', () => {
    const leg = arenas(TN, [
      tagged('t_c1', 'candidate', { arena_slot: 'c1-anthropic', arena_vendor: 'anthropic', status: 'done', created_at: 10 }),
      tagged('t_c2', 'candidate', { arena_slot: 'c2-openai', arena_vendor: 'openai', status: 'running', created_at: 11 }),
      tagged('t_j', 'judge', { arena_vendor: 'google', status: 'todo', created_at: 12 }),
      { id: 't_plain', workstream: TN, status: 'done', created_at: 13 },
    ], undefined)
    expect(leg.length).toBe(1)
    const l = must(leg[0])
    expect([l['arena_id'], l['target'], l['status'], l['legacy']]).toEqual(['ar_legacy01', 'define', null, true])
    expect((l['candidates'] as Rec[]).map(c => [c['slot'], c['vendor'], c['status']])).toEqual([['c1-anthropic', 'anthropic', 'done'], ['c2-openai', 'openai', 'running']])
    const judge = l['judge'] as Rec
    expect([judge['task_id'], judge['vendor'], judge['cross_vendor']]).toEqual(['t_j', 'google', null])
  })
})

interface PillRow { key: unknown; label: unknown; text: unknown; tone: unknown; href: unknown; title: unknown }
const pills = (decision: string, evidence: Rec, gh: ForgeLinks | null = GH_LINKS): PillRow[] =>
  (J(evidencePills({ decision, evidence } as never, gh)) as Rec[]).map(p => ({ key: p['key'], label: p['label'] || null, text: p['text'], tone: p['tone'] || null, href: p['href'] || null, title: p['title'] }))
const brief = (ps: readonly PillRow[]) => ps.map(x => [x.key, x.label, x.text, x.tone])
const byKey = (ps: readonly PillRow[]): Record<string, PillRow> => Object.fromEntries(ps.map(p => [String(p.key), p]))

describe('evidencePills for workstream-mode, arena, intake and eval decisions', () => {
  test('start_workstream shows the mode and a read-only pill only when read_only is true', () => {
    expect(brief(pills('start_workstream', { mode: 'investigate', read_only: true, skill: 'factonio:define', skip_define: false })).slice(0, 2))
      .toEqual([['mode', 'mode', 'investigate', 'info'], ['read_only', null, 'read-only', 'warn']])
    expect(brief(pills('start_workstream', { kind: 'perf', read_only: false }))).toEqual([['kind', 'mode', 'perf', 'info']])
  })

  test('arena decisions show the arena, target, candidate vendors (or a count) and the judge', () => {
    const spawn = pills('spawn_arena', { arena_id: 'ar_7f2c9a10', target: 'define', candidates: [{ slot: 'c1', vendor: 'anthropic' }, { slot: 'c2', vendor: 'openai' }], judge_task_id: 't_j' })
    expect(brief(spawn).slice(0, 3)).toEqual([['arena_id', 'arena', 'ar_7f2c9a10', null], ['target', 'target', 'define', null], ['candidates', 'candidates', 'anthropic · openai', null]])
    expect(brief(pills('arena_synthesis', { arena_id: 'ar_1', candidates: ['a', 'b', 'c', 'd'], judge_vendor: 'google' })))
      .toEqual([['arena_id', 'arena', 'ar_1', null], ['candidates', 'candidates', '4', null], ['judge_vendor', 'judge', 'google', null]])
  })

  test('issue intake triage and verify-fix pills link issues and PRs and tone the verdict', () => {
    const tri = brief(pills('issue_intake_triage', { repo: GH, issue_numbers: [412, 413, 414], counts: { stop_the_line: 1, actionable: 1, no_action: 1 }, stop_the_line: [412], actionable: [413], verify_existing_fix: [] }))
    expect(tri.slice(0, 3)).toEqual([['stop_the_line', null, 'stop the line 1', 'bad'], ['actionable', null, 'actionable 1', 'info'], ['issue_numbers', 'issues', '3', null]])
    expect(tri.map(x => x[0])).not.toContain('counts')
    const vf = byKey(pills('issue_intake_verify_fix', { pr_number: 44, head_sha: 'abcdef1234', issue_number: 412, verdict: 'verified_fix' }))
    expect(must(vf['issue_number']).href).toBe('https://github.com/omnim-ai/factonio/issues/412')
    expect(must(vf['issue_number']).text).toBe('#412')
    expect(must(vf['verdict']).tone).toBe('ok')
    expect(must(vf['pr_number']).href).toBe('https://github.com/omnim-ai/factonio/pull/44')
    const noGh = byKey(pills('issue_intake_verify_fix', { issue_number: 412, verdict: 'fix_incomplete' }, null))
    const issue = must(noGh['issue_number'])
    expect([issue.href, issue.label, issue.text]).toEqual([null, 'issue', '#412'])
    expect(must(noGh['verdict']).tone).toBe('bad')
  })

  test('skill_eval shows the winner (never a duplicate verdict), disqualified variants and ties', () => {
    const se = pills('skill_eval', { pair_id: 'p1', eval_phase: 'define', winner: 'B', winner_label: 'define-v3', verdict: 'B', decided_by: 'judge', disqualified: ['A'], scores: { A: 1 } })
    expect(brief(se).slice(0, 4)).toEqual([['winner_label', 'winner', 'define-v3', 'ok'], ['disqualified', 'disqualified', 'A', 'bad'], ['eval_phase', 'eval phase', 'define', null], ['decided_by', 'decided by', 'judge', null]])
    expect(se.map(x => x.key)).not.toContain('verdict')
    expect(brief(pills('skill_eval', { winner: 'none', disqualified: ['A', 'B'] }))).toEqual([['disqualified', 'disqualified', 'A, B', 'bad']])
    expect(brief(pills('skill_eval', { winner: 'tie' }))).toEqual([['winner', 'winner', 'tie', 'warn']])
  })

  test('keys outside their decision family still render through the generic loop', () => {
    expect(brief(pills('spawn_verify', { kind: 'diff', verdict: 'pass' }))).toEqual([['kind', 'kind', 'diff', null], ['verdict', 'verdict', 'pass', null]])
  })

  test('drop every private-barrier reference: keys, values, arrays, nested, fullwidth, ANSI-split, zero-width and control-char spellings', () => {
    const esc = String.fromCharCode(27)
    expect(pills('arena_synthesis', {
      holdout_files: 3, path: '/runs/x/holdout/a.md', note: 'HOLDOUT scenario 2', list: ['ok', 'holdout'], nested: { deep: ['x', { p: 'holdout' }] },
      wide: 'ｈｏｌｄｏｕｔ', ansi: `hold${esc}[31mout`, zw: 'hold\u200bout', ctrl: 'hold\u0007out', ['hold\u200dout_key']: 1,
    })).toEqual([])
    expect(pills('start_workstream', { holdout_dir: 'x' })).toEqual([])
    expect(pills('start_workstream', { mode: 'see holdout/' })).toEqual([])
  })
})

describe('summarizeHarnessBadge', () => {
  const full = { present: true, mode: 'full', required_hooks: 4, optional_hooks: 1, invariant_hooks: 2, visual_diff_hooks: 2, frozen_visual_hooks: 1, has_manifest_error: false }
  const absent = { present: false, mode: 'absent', required_hooks: 0, optional_hooks: 0, invariant_hooks: 0, visual_diff_hooks: 0, frozen_visual_hooks: 0, has_manifest_error: false }
  const hb = (h: unknown) => must(summarizeHarnessBadge(h), 'harness badge')

  test('full, single-hook, md-only, error and absent states with their tooltips', () => {
    const f = hb(full)
    expect([f.state, f.key, f.text]).toEqual(['ok', 'harness', '5 hooks · 1 frozen'])
    expect(f.title.split('\n')).toEqual(['Harness · full mode', '4 required + 1 optional hooks', '2 invariant · 2 visual_diff (1 frozen baseline)', 'Read from .factonio/harness.json'])
    expect(hb({ ...full, required_hooks: 1, optional_hooks: 0, frozen_visual_hooks: 0, visual_diff_hooks: 0 }).text).toBe('1 hook')
    const md = hb({ ...full, mode: 'verify_md_only', required_hooks: 0, optional_hooks: 0 })
    expect([md.state, md.text]).toEqual(['ok', 'md only'])
    // An error wins over present.
    const err = hb({ ...full, has_manifest_error: true })
    expect([err.state, err.text]).toEqual(['error', 'error'])
    expect(err.title).toContain('Run: hermes factonio harness check')
    const a = hb(absent)
    expect([a.state, a.key, a.text]).toEqual(['absent', null, 'no harness'])
    for (const b of [f, md, err, a]) expect(b.sr).toBeTruthy()
  })

  test('garbage counts read zero; legacy and nullish payloads render nothing', () => {
    const g = hb({ present: true, mode: '<b>', required_hooks: -1, optional_hooks: 'x', frozen_visual_hooks: 1.5 })
    expect(g.text).toBe('0 hooks')
    expect(g.title).toContain('Harness · unknown mode')
    expect(summarizeHarnessBadge(undefined)).toBeNull()
    expect(summarizeHarnessBadge(null)).toBeNull()
  })
})

// --- dashboard ------------------------------------------------------------------------------------

const REPO_DEFAULTS = { merge_policy: 'auto', publish_policy: 'ask', max_retries: 3, design_provider: 'hermes', design_approval: 'ask' }
const REPO_A = { slug: 'tozes-factonio', repo: 'tozes/factonio', forge: 'github', host: null, url: 'https://github.com/tozes/factonio', path: '/home/tozes/dev/factonio', default_branch: 'main', merge_policy: 'auto', publish_policy: 'auto', max_retries: 3, design_provider: null, design_approval: null, effective_design_provider: 'hermes', effective_design_approval: 'ask', resolved_design_provider: 'hermes', has_required_checks: false, models: {}, generated_rebuild_command: null }
const REPO_B = { slug: 'acme-web-dashboard', repo: 'acme/web-dashboard', forge: 'github', host: null, url: 'https://github.com/acme/web-dashboard', path: '/home/tozes/workspace/projects/acme-web-dashboard', default_branch: 'develop', merge_policy: 'ask', publish_policy: 'ask', max_retries: 5, design_provider: 'hermes', design_approval: 'auto', effective_design_provider: 'hermes', effective_design_approval: 'auto', resolved_design_provider: 'hermes', has_required_checks: true, models: {}, generated_rebuild_command: ['bun', 'run', 'build:desktop'] }
const FULL_HARNESS = { present: true, mode: 'full', required_hooks: 4, optional_hooks: 1, invariant_hooks: 2, visual_diff_hooks: 2, frozen_visual_hooks: 1, has_manifest_error: false }
const REPOS = [
  { ...REPO_A, slug: 'omnim-ai-factonio', repo: GH, url: `https://github.com/${GH}`, harness: FULL_HARNESS },
  { ...REPO_B, slug: 'acme-api', repo: 'acme/api', url: 'https://github.com/acme/api', harness: { ...FULL_HARNESS, mode: 'verify_md_only', required_hooks: 0, optional_hooks: 0, frozen_visual_hooks: 0 } },
  { ...REPO_A, slug: 'acme-web', repo: 'acme/web', harness: { ...FULL_HARNESS, has_manifest_error: true } },
  { ...REPO_B, slug: 'acme-cli', repo: 'acme/cli', harness: { present: false, mode: 'absent', required_hooks: 0, optional_hooks: 0, invariant_hooks: 0, visual_diff_hooks: 0, frozen_visual_hooks: 0, has_manifest_error: false } },
  { ...REPO_A, slug: 'acme-old', repo: 'acme/old' },
]
const TW = PERF
const TI = INV
const row = (id: string, ts: string, o: Rec): Rec => ({ id, ts, actor: 'orchestrator', repo_slug: 'omnim-ai-factonio', why: '', result: 'recorded', is_superseded: false, superseded_by: [], supersedes_id: null, card_id: null, ...o })
const DECISIONS = [
  row('d_w01', '2026-11-27T10:00:00.000000+00:00', { workstream: TW, decision: 'start_workstream', phase: 'define', result: 'spawned', evidence: { mode: 'perf', read_only: false } }),
  row('d_w02', '2026-11-27T10:05:00.000000+00:00', { workstream: TI, decision: 'start_workstream', phase: 'define', result: 'spawned', evidence: { mode: 'investigate', read_only: true } }),
  row('d_w03', '2026-11-27T10:10:00.000000+00:00', { workstream: TW, decision: 'arena_synthesis', phase: 'design', result: 'synthesized', evidence: { arena_id: 'ar_7f2c9a10', target: 'design', candidates: [{ vendor: 'anthropic' }, { vendor: 'openai' }], judge_vendor: 'google', holdout_files: 3 } }),
  row('d_w04', '2026-11-27T10:15:00.000000+00:00', { workstream: TW, decision: 'issue_intake_triage', phase: 'intake', result: 'stop_the_line', evidence: { repo: GH, issue_numbers: [412, 413], counts: { stop_the_line: 1 }, stop_the_line: [412], actionable: [] } }),
  row('d_w05', '2026-11-27T10:20:00.000000+00:00', { workstream: TW, decision: 'issue_intake_verify_fix', phase: 'intake', result: 'verified_fix', evidence: { issue_number: 412, verdict: 'verified_fix', note: 'see holdout/s1' } }),
  row('d_w06', '2026-11-27T10:25:00.000000+00:00', { workstream: TW, decision: 'harness_audit', phase: 'harness', result: 'doc_drift', evidence: { drifted: true } }),
  row('d_w07', '2026-11-27T10:30:00.000000+00:00', { workstream: TW, decision: 'skill_eval', phase: 'eval', actor: 'eval', result: 'decided', evidence: { eval_phase: 'define', winner: 'B', winner_label: 'define-v3', verdict: 'B', decided_by: 'judge', disqualified: [] } }),
  row('d_w08', '2026-11-27T10:35:00.000000+00:00', { workstream: TW, decision: 'skill_eval', phase: 'eval', actor: 'eval', result: 'no_winner', evidence: { eval_phase: 'verify', winner: 'none', disqualified: ['A', 'B'] } }),
  row('d_w09', '2026-11-27T10:40:00.000000+00:00', { workstream: TI, decision: 'spawn_implement', phase: 'implement', result: 'flaky', evidence: {} }),
]

function mountDashboard(tab: string, decisions: readonly Rec[] = DECISIONS): Mounted {
  const summary = { total: decisions.length, active: decisions.length, superseded: 0, by_workstream: { [TW]: 7, [TI]: 2 } }
  env.queryData = { repos: ready({ repos: REPOS, defaults: REPO_DEFAULTS }), trail: ready({ decisions, summary }) }
  return mountPage(tab)
}

function readBadge(td: unknown) {
  const b = find(td, hasCls('fc-harness'))?.node
  if (b === undefined) return null
  const k = find(b, hasCls('fc-harness-k'))?.node
  return { state: b.props['data-state'], text: normText(within(b, hasCls('fc-harness-t'), 'badge text')), key: k === undefined ? null : normText(k), icon: iconOf(b) }
}

function readRepoRow(tr: HostNode) {
  const tds = kidsOf(tr).filter(isHostNode)
  const first = must(tds[0], 'first cell')
  const last = must(tds.at(-1), 'actions cell')
  return { cells: tds.length, firstCell: childClasses(first), actions: childClasses(within(last, hasCls('fc-act-btns'), 'action buttons')), badge: readBadge(last) }
}

describe('dashboard repository harness badge', () => {
  test('the harness pill is the Audit toggle in the actions cell; legacy repositories render none', () => {
    const tree = mountDashboard('repositories').render()
    const tbl = must(find(tree, n => n.type === 'table' && classOf(n).includes('fc-repos')), 'repositories table').node
    expect([findAll(tbl, n => n.type === 'col').length, findAll(tbl, n => n.type === 'th').length]).toEqual([7, 7])
    const r = Object.fromEntries(findAll(tbl, n => n.type === 'tr' && Boolean(n.props['data-slug'])).map(h => [String(h.node.props['data-slug']), readRepoRow(h.node)]))
    expect(Object.keys(r)).toEqual(['omnim-ai-factonio', 'acme-api', 'acme-web', 'acme-cli', 'acme-old'])
    for (const [slug, x] of Object.entries(r)) expect([slug, x.cells]).toEqual([slug, 7])
    const om = must(r['omnim-ai-factonio'])
    expect(om.firstCell).toEqual(['fc-trunc fc-repo-name', 'fc-trunc fc-repo-forge', 'fc-trunc fc-repo-path'])
    expect(om.actions).toEqual(['fc-harness', 'fc-btn fc-btn--s'])
    expect(om.badge).toEqual({ state: 'ok', key: 'harness', text: '5 hooks · 1 frozen', icon: 'shieldOk' })
    const badge = (slug: string) => must(must(r[slug]).badge, `${slug} badge`)
    expect([badge('acme-api').text, badge('acme-api').icon]).toEqual(['md only', 'shieldOk'])
    expect([badge('acme-web').state, badge('acme-web').icon]).toEqual(['error', 'attention'])
    expect([badge('acme-cli').state, badge('acme-cli').key, badge('acme-cli').icon]).toEqual(['absent', null, 'shield'])
    const old = must(r['acme-old'])
    expect(old.badge).toBeNull()
    expect(old.actions).toEqual(['fc-btn fc-btn--s', 'fc-btn fc-btn--s'])
  })
})

// Decision Trail readers (`/factonio?tab=decisions`).
const trailSection = (tree: unknown): HostNode => must(find(tree, n => n.type === 'section' && n.props['aria-labelledby'] === 'fc-trail-h'), 'Decision Trail').node
const trailSelectNode = (tree: unknown, filter: string): HostNode =>
  within(trailSection(tree), n => n.type === 'select' && n.props['data-filter'] === filter, `${filter} filter`)
function trailSelect(m: Mounted, tree: unknown, filter: string, value: string): unknown {
  const onChange = trailSelectNode(tree, filter).props['onChange'] as (e: { target: { value: string } }) => void
  onChange({ target: { value } })
  return m.render()
}
const optionsOf = (n: HostNode) => findAll(n, x => x.type === 'option').map(o => [o.node.props['value'], normText(o.node)])
const phaseGroups = (tree: unknown) => findAll(trailSelectNode(tree, 'phase'), n => n.type === 'optgroup').map(g => [
  g.node.props['label'], findAll(g.node, n => n.type === 'option').map(o => [o.node.props['value'], normText(o.node), Boolean(o.node.props['disabled'])]),
])
const readPill = (p: HostNode) => ({ ev: p.props['data-ev'], text: normText(p), tone: opt(p.props['data-tone']), href: opt(p.props['href']) })
function readTrailRow(r: HostNode) {
  const main = within(r, hasCls('fc-dh-main'), 'row main')
  const res = within(main, hasCls('fc-dh-result'), 'row result')
  return {
    id: String(r.props['data-id']),
    actor: within(main, hasCls('fc-dh-actor'), 'row actor').props['data-actor'],
    result: normText(res),
    tone: opt(res.props['data-tone']),
    pills: findAll(main, n => hasCls('fc-chip')(n) && Boolean(n.props['data-ev'])).map(h => readPill(h.node)),
  }
}
const trailRows = (tree: unknown) => findAll(trailSection(tree), hasCls('fc-dh-row')).map(h => readTrailRow(h.node))
const wsPill = (r: ReturnType<typeof readTrailRow>): unknown => r.pills.find(p => p.ev === 'workstream')?.text ?? null

describe('dashboard Decision Trail: 12-phase bar, workstream modes and workflow-event tones', () => {
  test('the phase filter groups Delivery, Factory and Signals, disabling empty phases', () => {
    const tree = mountDashboard('decisions').render()
    expect(phaseGroups(tree)).toEqual([
      ['Delivery', [['define', 'define (2)', false], ['design', 'design (1)', false], ['build', 'build (1)', false], ['verify', 'verify (0)', true], ['publish', 'publish (0)', true], ['gate', 'gate (0)', true], ['merge', 'merge (0)', true]]],
      ['Factory', [['intake', 'intake (2)', false], ['harness', 'harness (1)', false], ['eval', 'eval (2)', false]]],
      ['Signals', [['escape', 'escape (0)', true], ['watchdog', 'watchdog (0)', true]]],
    ])
    expect(optionsOf(trailSelectNode(tree, 'workstream')).slice(1)).toEqual([
      ['omnim-ai-factonio-cache-miss-spike', 'cache-miss-spike · investigate · read-only'],
      ['omnim-ai-factonio-wave-5-desktop-ui', 'wave-5-desktop-ui · perf'],
    ])
  })

  test('rows show the eval actor, linked issues and at most three pills plus an inspector count', () => {
    const rows = Object.fromEntries(trailRows(mountDashboard('decisions').render()).map(r => [r.id, r]))
    expect(must(rows['d_w07']).actor).toBe('eval')
    expect(must(must(rows['d_w05']).pills[0]).href).toBe('https://github.com/omnim-ai/factonio/issues/412')
    expect(must(rows['d_w03']).pills.map(p => p.ev)).toEqual(['arena_id', 'target', 'candidates', 'more'])
  })

  test('workstream pills carry the mode except on start_workstream rows; empty filters name the mode', () => {
    const m = mountDashboard('decisions')
    let tree = trailSelect(m, m.render(), 'phase', 'eval')
    const evalRows = trailRows(tree)
    expect(evalRows.map(r => r.id)).toEqual(['d_w08', 'd_w07'])
    expect(evalRows.map(wsPill)).toEqual(['ws wave-5-desktop-ui perf', 'ws wave-5-desktop-ui perf'])
    tree = trailSelect(m, tree, 'phase', 'define')
    expect(Object.fromEntries(trailRows(tree).map(r => [r.id, wsPill(r)]))).toEqual({ d_w02: 'ws cache-miss-spike', d_w01: 'ws wave-5-desktop-ui' })
    tree = trailSelect(m, trailSelect(m, tree, 'workstream', TI), 'phase', 'eval')
    const box = within(trailSection(tree), n => n.props['className'] === 'fc-trail-state', 'empty state')
    expect(findAll(box, hasCls('fc-chip')).map(h => normText(h.node))).toEqual(['preset: Key Decisions', 'workstream cache-miss-spike investigate', 'phase eval'])
    expect(barrierStrings(tree)).toEqual([])
    fire(find(trailSection(tree), n => n.type === 'button' && n.props['data-action'] === 'clear'))
    expect(barrierStrings(m.render())).toEqual([])
  })

  test('workflow-event result codes map to ok / bad / warn / info tones', () => {
    const codes = ['synthesized', 'verified_fix', 'decided', 'clean', 'stop_the_line', 'fix_incomplete', 'no_winner', 'proof_failed', 'product_regression', 'flaky', 'not_reproduced', 'tie', 'harness_gap', 'doc_drift', 'actionable', 'no_action']
    const decisions = codes.map((r, i) => row(`d_t${i}`, `2026-11-26T10:${String(i).padStart(2, '0')}:00Z`, { workstream: TW, decision: 'wave5_result', phase: 'eval', result: r, evidence: {} }))
    const tones = Object.fromEntries(trailRows(mountDashboard('decisions', decisions).render()).map(r => [r.result, r.tone]))
    expect(tones).toEqual({
      synthesized: 'ok', verified_fix: 'ok', decided: 'ok', clean: 'ok',
      stop_the_line: 'bad', fix_incomplete: 'bad', no_winner: 'bad', proof_failed: 'bad', product_regression: 'bad',
      flaky: 'warn', not_reproduced: 'warn', tie: 'warn', harness_gap: 'warn', doc_drift: 'warn',
      actionable: 'info', no_action: 'info',
    })
  })
})
