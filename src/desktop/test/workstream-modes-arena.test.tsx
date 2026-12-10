// Workstream modes and Arena pure helpers: workstream modes (perf / refactor / investigate + read-only report),
// arena card tags and drawer rows, Decision Trail evidence pills for workstream-mode, arena, intake and eval
// decisions, and the Repositories harness badge summary; none ever leak private-barrier text.
import { describe, expect, test } from 'bun:test'
import { must } from './harness'
import { computeWorkstreamArenas, workstreamMode } from '../pure/panels'
import { summarizeHarnessBadge } from '../pure/repos'
import { type ForgeLinks, forgeLinks } from '../pure/forge'
import { evidencePills } from '../pure/trail'

type Rec = Record<string, unknown>
const J = (v: unknown): unknown => JSON.parse(JSON.stringify(v))
const BARRIER = /holdout/i

// --- fixtures -------------------------------------------------------------------------------------

const TN = 'omnim-ai-factonio-wave-5-ui'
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
