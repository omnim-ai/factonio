// The Ledger's flagged rows and evidence drafting (views/ledger, UI-v2.2 evidence-draft-desktop): the served
// `Flagged N` count, findings in words with their closability and one row button, the composer anchored inside its
// row, `Draft from session` (capability, setup hint, in-flight, every served status, 429 and errors), provenance,
// `Couldn't verify`, key suggestions, the zero-write guarantee and `evidence.drafted_with` on save.
// No JSX: this module loads before the harness mocks the jsx-runtime.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { PluginRestOptions, UseQueryOptions } from '@hermes/plugin-sdk'
import type { Hit, HostNode, Mounted, QueryResult } from './harness'
import { byAttr, cls, deferred, env, find, findAll, get, makeEvent, mountArea, must, normText, setLocation, tick } from './harness'
import type { EvidenceDraftResponse, LedgerItem, LedgerResponse } from '../types/api.generated'

const { applyEvidenceDraft, decisionBody, draftedWith, newDraft } = await import('../views/ledger/draft')
const { presetOptions } = await import('../views/ledger/filters')
const { findingText } = await import('../views/ledger/LedgerRow')
const { STYLES } = await import('../styles/styles')

type Rec = Record<string, unknown>
type Opts = UseQueryOptions<unknown>

const CAPS = ['v2_events', 'v2_trail', 'v2_trail_decisions', 'v2_meta_taxonomy', 'v2_repos', 'v2_inbox', 'v2_workstreams', 'v2_evidence_draft']
const WS = 'omnim-ai-factonio-ui-v2'
const NOW = Date.UTC(2026, 11, 11, 9, 0)
const CODES = ['missing_evidence', 'weak_evidence', 'unclosed_escalation', 'gate_loosening']

function item(id: string, o: Partial<LedgerItem> = {}): LedgerItem {
  return {
    id, ts: new Date(NOW).toISOString(), ts_ms: NOW, code: 'land_change', canonical_code: 'land_change', label: 'Change landed', category: 'gate',
    importance: 'key', kind: 'land_change', result: 'merged', result_label: 'Merged', result_tone: 'ok', actor: 'orchestrator', actor_kind: 'system',
    workstream: WS, repo: 'omnim-ai-factonio', repo_registered: true, card_id: 't_1', phase: 'merge', why: `Row ${id}.`,
    evidence: { merged_pr: 349 }, supersedes_id: null, superseded_by: [], is_superseded: false, flagged: true, flag_kinds: ['weak_evidence'], finding_resolution: 'correction', ...o,
  }
}

const ROWS: LedgerItem[] = [
  item('d_fix'),
  item('d_res', { label: 'Mechanical Verification', flag_kinds: ['missing_evidence', 'unclosed_escalation'], finding_resolution: 'note_only', phase: 'verify' }),
  item('d_gate', { flag_kinds: ['gate_loosening'] }),
  item('d_ok', { flagged: false, flag_kinds: [], finding_resolution: null }),
]

const page = (items: LedgerItem[], o: Partial<LedgerResponse> = {}): LedgerResponse => ({
  items, next_cursor: null, has_more: false, total_count: items.length, facets: { by_category: {}, by_repo: {}, by_result_tone: {}, by_actor_kind: {} },
  evidence_draft: { model_configured: true }, ...o,
})

const KEYS = ['change_id', 'pr_number', 'commit', 'url']
const TAXONOMY = {
  version: '1', decision_types: [], results: [], stages: [], workstream_statuses: [], inbox_kinds: [], categories: [],
  phases: [{ code: 'build', label: 'Build' }, { code: 'merge', label: 'Merge' }, { code: 'verify', label: 'Verify' }], evidence_keys: KEYS,
}

const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }

interface Env { caps?: string[]; trail?: LedgerResponse; taxonomy?: unknown; audit?: number | null; wsAudit?: number }

function v2Env({ caps = CAPS, trail = page(ROWS), taxonomy = TAXONOMY, audit = 47, wsAudit = 5 }: Env = {}): void {
  const answers: Record<string, () => QueryResult> = {
    status: () => ok({ capabilities: caps, attention: null }), trail: () => ok(trail), taxonomy: () => ok(taxonomy), repos: () => ok({ defaults: {}, repos: [] }),
    inbox: () => (audit === null ? LOADING : ok({ items: [], summary: { audit_count: audit } })), workstream: () => ok({ audit_count: wsAudit }),
  }
  env.queryData = { v2: (o: Opts) => answers[String(o.queryKey[2])]?.() ?? LOADING }
}

function draftRes(o: Partial<EvidenceDraftResponse> = {}): EvidenceDraftResponse {
  return {
    decision_id: 'd_fix', status: 'drafted', closes_finding: true,
    draft: {
      kind: 'correction', phase: 'merge', why: 'PR #349 landed; the row recorded it under merged_pr.',
      evidence: [
        { key: 'pr_number', value: '349', source: 'Row evidence', ref: 'merged_pr', quote: 'merged_pr: 349', confidence: 'high' },
        { key: 'commit', value: '9c4e1a27d3b5', source: 'Session', ref: 'sess_7f21', quote: 'landed at 9c4e1a27d3b5', confidence: 'medium' },
      ],
    },
    unverified: [{ claim: 'CI run link', reason: 'no run URL appears in any excerpt.' }],
    sources: [{ kind: 'trail', available: true, reason: null }, { kind: 'card', available: true, reason: null }, { kind: 'session', available: true, reason: null }],
    model: { slot: 'factonio_evidence', model_short: 'claude-haiku-4-5' }, ...o,
  }
}

type Handler = (path: string, opts?: PluginRestOptions) => unknown

function mountLedger(query = '&preset=flagged', rest?: Handler) {
  const m = mountArea('page', rest === undefined ? {} : { rest })
  setLocation(`#/factonio?tab=ledger${query}`)
  return { m, at: () => { m.render(); return m.render() } }
}

const act = (tree: unknown, action: string): HostNode => get(tree, byAttr('data-action', action), action)
const click = (n: HostNode) => (n.props['onClick'] as (e: unknown) => unknown)(makeEvent())
const change = (n: HostNode, value: unknown) => (n.props['onChange'] as (e: unknown) => unknown)({ target: { value, checked: value } })
const named = (tree: unknown, name: string): HostNode => get(tree, byAttr('name', name), name)
const settle = async () => { for (let i = 0; i < 6; i++) await tick() }
const row = (tree: unknown, id: string): HostNode => get(tree, n => n.type === 'li' && n.props['data-id'] === id, `row ${id}`)
const formHit = (tree: unknown): Hit => must(find(tree, n => n.type === 'form'), 'composer')
const form = (tree: unknown): HostNode => formHit(tree).node
/** Every class token of a node, sorted: only order and spacing are free. */
const classes = (n: HostNode): string[] => cls(n).split(/[ \t\n\f\r]+/).filter(Boolean).sort()
const hasClass = (c: string) => (n: HostNode): boolean => classes(n).includes(c)
const byClass = (tree: unknown, c: string) => get(tree, byAttr('className', c), c)
const postsTo = (m: Mounted, path: string) => m.posts().filter(p => p.path === path).map(p => p.opts?.body as Rec)
const evInputs = (tree: unknown) => findAll(tree, n => String(n.props['aria-label']).startsWith('Evidence ') && n.type === 'input').map(h => h.node.props['value'])

/** Opens `Add evidence` on `d_fix`; `answer` is what `POST /v2/trail/evidence-draft` resolves (or a promise / thrower). */
function openEvidence(answer: () => unknown, o: Env = {}) {
  v2Env(o)
  const l = mountLedger('&preset=flagged', path => {
    if (path === '/v2/trail/evidence-draft') return answer()
    if (path === '/v2/trail/decisions') return { ok: true, replayed: false, decision: item('d_new', { flagged: false }) }
    return {}
  })
  click(act(row(l.at(), 'd_fix'), 'add-evidence'))
  return l
}

beforeEach(() => { env.navigations.length = 0; env.notifications.length = 0; env.scrolls.length = 0 })
afterEach(() => { env.queryData = {} })

describe('pure: findings in words, Flagged count and applying a draft', () => {
  test('each served code has one sentence, then the closability; an unknown code never shows raw', () => {
    expect(findingText(item('a', { flag_kinds: CODES })))
      .toBe('No evidence was recorded. The evidence names no verifiable artifact. This escalation was never closed. A harness gate was loosened. A correction with evidence closes it.')
    expect(findingText(item('b', { flag_kinds: ['missing_evidence'], finding_resolution: 'note_only' }))).toBe('No evidence was recorded. A correction cannot close it; you can add a note.')
    const old = { ...item('c', { flag_kinds: ['novel_kind'] }) } as Partial<LedgerItem>
    delete old.finding_resolution
    expect(findingText(old as LedgerItem)).toBe('The audit flagged this row. A correction with evidence closes it.')
  })

  test('Flagged carries the served count in the Seg slot; nothing when it is not served', () => {
    expect(presetOptions(47).filter(o => o.count !== undefined)).toEqual([{ value: 'flagged', label: 'Flagged', count: 47 }])
    expect(presetOptions(null).some(o => o.count !== undefined)).toBe(false)
  })

  test('a draft keeps the owner rows, drops blank and earlier drafted rows, fills an empty Text and names its drafter', () => {
    const base = { ...newDraft('evidence', must(ROWS[0]), TAXONOMY.phases), evidence: [{ key: 'pr', value: '1' }, { key: '', value: '' }, { key: 'old', value: 'x', prov: { source: 'Card', ref: 'r', quote: 'x', confidence: 'low' as const, drafter: 'deterministic' } }] }
    const out = applyEvidenceDraft(base, draftRes())
    expect([out.evidence.map(r => [r.key, r.prov?.source ?? null, r.prov?.drafter ?? null]), out.why])
      .toEqual([[['pr', null, null], ['pr_number', 'Row evidence', 'model:claude-haiku-4-5'], ['commit', 'Session', 'model:claude-haiku-4-5']], 'PR #349 landed; the row recorded it under merged_pr.'])
    expect([applyEvidenceDraft({ ...base, why: 'Mine.' }, draftRes({ model: null })).why, applyEvidenceDraft(base, draftRes({ model: null })).evidence.map(r => r.prov?.drafter ?? null)]).toEqual(['Mine.', [null, 'deterministic', 'deterministic']])
    const nothing = draftRes({ status: 'nothing_found', draft: { kind: 'correction', phase: 'merge', why: 'x', evidence: [] } })
    expect(applyEvidenceDraft(base, nothing)).toBe(base)
    // `drafted_with` rides along only while a drafted row survives the owner's edits.
    const body = decisionBody({ ...out, phase: 'merge' }, must(ROWS[0]), '')
    expect(body['evidence']).toEqual({ pr: '1', pr_number: '349', commit: '9c4e1a27d3b5', drafted_with: 'model:claude-haiku-4-5' })
    const removed = decisionBody({ ...out, evidence: out.evidence.filter(r => r.prov === undefined) }, must(ROWS[0]), '')
    expect(removed['evidence']).toEqual({ pr: '1' })
  })

  test('owner rows win: a proposed key an owner row (typed or edited) holds is skipped and counted as kept', () => {
    const prov = { source: 'Card', ref: 'r', quote: 'x', confidence: 'low' as const, drafter: 'model:claude-haiku-4-5' }
    const evidence = [{ key: ' pr_number ', value: '777' }, { key: 'commit', value: 'mine', prov, edited: true }, { key: 'url', value: 'old', prov }]
    const out = applyEvidenceDraft({ ...newDraft('evidence', must(ROWS[0]), TAXONOMY.phases), evidence }, draftRes())
    expect([out.evidence.map(r => [r.key, r.value, r.edited === true]), out.applied]).toEqual([[[' pr_number ', '777', false], ['commit', 'mine', true]], { added: 0, kept: ['pr_number', 'commit'] }])
    // An edited drafted row still makes the correction draft-derived.
    expect(decisionBody({ ...out, phase: 'merge' }, must(ROWS[0]), '')['evidence']).toEqual({ pr_number: '777', commit: 'mine', drafted_with: 'model:claude-haiku-4-5' })
    expect(() => decisionBody({ ...out, evidence: [...evidence, { key: 'pr_number', value: '1' }] }, must(ROWS[0]), '')).toThrow('duplicate evidence keys')
    // Only keys an owner row holds count as kept, once each; a key the response repeats is dropped, not "kept".
    const res = draftRes()
    const [pr, commit] = res.draft.evidence as [typeof res.draft.evidence[0], typeof res.draft.evidence[0]]
    const twice = { ...res, draft: { ...res.draft, evidence: [pr, { ...pr, value: '350' }, commit, { ...commit, value: 'other' }] } }
    const again = applyEvidenceDraft({ ...newDraft('evidence', must(ROWS[0]), TAXONOMY.phases), evidence: [{ key: 'pr_number', value: '777' }] }, twice)
    expect([again.evidence.map(r => [r.key, r.value]), again.applied]).toEqual([[['pr_number', '777'], ['commit', '9c4e1a27d3b5']], { added: 1, kept: ['pr_number'] }])
  })

  test('drafted_with comes from the surviving drafted rows: a retry never relabels a kept row, and no model is ever dropped', () => {
    const A = draftRes({ model: { slot: 'factonio_evidence', model_short: 'model-A' } })
    const res = (model: string | null, key: string) => draftRes({ model: model === null ? null : { slot: 'factonio_evidence', model_short: model }, draft: { ...A.draft, evidence: [{ key, value: 'v', source: 'Card', ref: 'c', quote: 'q', confidence: 'low' }] } })
    const first = applyEvidenceDraft({ ...newDraft('evidence', must(ROWS[0]), TAXONOMY.phases), phase: 'merge', why: 'W.' }, A)
    const edited = { ...first, evidence: first.evidence.map((r, i) => (i === 1 ? { ...r, value: 'mine', edited: true } : r)) }
    const saved = (d: typeof first) => (decisionBody(d, must(ROWS[0]), '')['evidence'] as Rec | undefined)?.['drafted_with']
    // 1. A deterministic retry adds a row beside the kept edited model-A row.
    const det = applyEvidenceDraft(edited, res(null, 'url'))
    expect([det.evidence.map(r => [r.key, r.prov?.drafter]), saved(det)]).toEqual([[['commit', 'model:model-A'], ['url', 'deterministic']], 'model:model-A'])
    // 2. Deleting the kept model-A row leaves only the deterministic one.
    expect(saved({ ...det, evidence: det.evidence.filter(r => r.key !== 'commit') })).toBe('deterministic')
    // 3. A no-op retry (nothing found, or every proposal colliding) keeps model-A.
    const nothing = draftRes({ model: null, status: 'nothing_found', draft: { ...A.draft, evidence: [] } })
    expect([saved(applyEvidenceDraft(edited, nothing)), saved(applyEvidenceDraft(edited, res(null, 'commit')))]).toEqual(['model:model-A', 'model:model-A'])
    // 4. A model-B retry keeps model-A alongside; removing the model-B row reverts to model-A.
    const both = applyEvidenceDraft(edited, res('model-B', 'url'))
    expect([saved(both), saved({ ...both, evidence: both.evidence.filter(r => r.key !== 'url') })]).toEqual(['model:model-A,model:model-B', 'model:model-A'])
    // 5. With every drafted row gone, only the owner's rows are saved and drafted_with is omitted.
    expect(decisionBody({ ...det, evidence: [{ key: 'pr_number', value: '7' }] }, must(ROWS[0]), '')['evidence']).toEqual({ pr_number: '7' })
    expect([draftedWith([]), draftedWith([{ key: 'k', value: 'v' }])]).toEqual([null, null])
  })
})

describe('Flagged rows', () => {
  test('`Flagged 47` from the global inbox; a workstream scope shows that workstream\'s count; none when unserved', () => {
    const flagged = (tree: unknown) => normText(get(get(tree, byAttr('aria-label', 'Category')), byAttr('data-value', 'flagged')))
    v2Env()
    expect(flagged(mountLedger().at())).toBe('Flagged 47')
    v2Env()
    expect(flagged(mountLedger(`&preset=flagged&workstream=${WS}`).at())).toBe('Flagged 5')
    v2Env({ audit: null })
    expect(flagged(mountLedger().at())).toBe('Flagged')
  })

  test('each flagged row shows its finding in words and one button; no raw code anywhere in the Ledger, even expanded', () => {
    v2Env()
    const l = mountLedger()
    let tree = l.at()
    for (const id of ['d_fix', 'd_res', 'd_gate']) click(get(row(tree, id), byAttr('data-action', 'toggle-row')))
    tree = l.at()
    const line = (id: string) => [normText(get(row(tree, id), hasClass('fc2-led-finding-text'))), findAll(get(row(tree, id), hasClass('fc2-led-finding')), n => n.type === 'button').map(h => [h.node.props['data-action'], classes(h.node), normText(h.node)])]
    expect(line('d_fix')).toEqual(['The evidence names no verifiable artifact. A correction with evidence closes it.', [['add-evidence', ['fc2-btn', 'fc2-btn--sm'], 'Add evidence']]])
    expect(line('d_res')).toEqual(['No evidence was recorded. This escalation was never closed. A correction cannot close it; you can add a note.', [['add-note', ['fc2-btn', 'fc2-btn--sm'], 'Add note']]])
    expect(line('d_gate')).toEqual(['A harness gate was loosened. A correction with evidence closes it.', [['add-evidence', ['fc2-btn', 'fc2-btn--sm'], 'Add evidence']]])
    expect(find(row(tree, 'd_ok'), hasClass('fc2-led-finding'))).toBeNull()
    const all = normText(tree)
    expect(CODES.filter(c => all.includes(c))).toEqual([])
  })

  test('without v2_trail_decisions the finding still reads in words, with no button', () => {
    v2Env({ caps: ['v2_trail', 'v2_meta_taxonomy'] })
    const tree = mountLedger().at()
    expect([normText(byClass(row(tree, 'd_fix'), 'fc2-led-finding-text')), find(tree, byAttr('data-action', 'add-evidence'))]).toEqual(['The evidence names no verifiable artifact. A correction with evidence closes it.', null])
  })
})

describe('anchored composer', () => {
  test('Add evidence mounts inside its row under the finding line: row tinted, its button hidden, nothing scrolls or moves focus', () => {
    v2Env()
    const l = mountLedger()
    const focusBefore = l.m.focusLog.length
    click(act(row(l.at(), 'd_fix'), 'add-evidence'))
    const tree = l.at()
    const hit = formHit(tree)
    const li = row(tree, 'd_fix')
    const kids = (li.props['children'] as unknown[]).flat().filter(Boolean) as HostNode[]
    expect([hit.anc.some(a => a === li), li.props['data-composing'], find(li, byAttr('data-action', 'add-evidence')), hit.node.props['data-anchor']]).toEqual([true, 'true', null, 'row'])
    expect(kids.map(k => String(k.props['className'] ?? k.type))).toEqual(['fc2-led-main', 'fc2-led-finding', 'fc2-led-composer'])
    expect([env.scrolls, l.m.focusLog.length - focusBefore, row(tree, 'd_res').props['data-composing'], findAll(tree, n => n.type === 'form').length]).toEqual([[], 0, 'false', 1])
  })

  test('header buttons keep mounting the composer at the top; one composer at a time', () => {
    v2Env()
    const l = mountLedger()
    click(act(row(l.at(), 'd_fix'), 'add-evidence'))
    click(act(l.at(), 'cancel'))
    click(act(l.at(), 'note-new'))
    let tree = l.at()
    expect([formHit(tree).anc.some(a => a.type === 'li'), row(tree, 'd_fix').props['data-composing'], normText(get(form(tree), n => n.type === 'h3'))]).toEqual([false, 'false', 'Add note or correction'])
    click(act(row(tree, 'd_res'), 'add-note'))
    tree = l.at()
    expect([findAll(tree, n => n.type === 'form').length, formHit(tree).anc.some(a => a.props['data-id'] === 'd_res')]).toEqual([1, true])
  })

  test('Add evidence: title, sentence, draft strip, Evidence with suggestions, Text, Phase, Add correction and the footer; no target or kind picker', () => {
    const l = openEvidence(() => draftRes())
    const f = form(l.at())
    expect(normText(f)).toStartWith('Add evidence A correction supersedes this row. It closes the finding when its evidence names something checkable, such as a pull request, commit or proof command. Draft from session Proposes evidence rows from this row\'s Trail, card and session for you to check. Evidence (a recognized key closes the finding)')
    expect([find(f, byAttr('name', 'fc2-led-kind')), find(f, n => String(n.props['className']).includes('fc2-led-target'))]).toEqual([null, null])
    expect(normText(f)).toContain('Text (required)')
    expect(normText(byClass(f, 'fc2-led-foot'))).toBe('Add correction Cancel Nothing is recorded until you click Add correction.')
    expect(classes(act(f, 'save'))).toEqual(['fc2-btn', 'fc2-btn--pri'])
    const keyInput = get(f, byAttr('aria-label', 'Evidence 1 key'))
    const list = get(f, n => n.type === 'datalist')
    expect([keyInput.props['list'], list.props['id'], findAll(list, n => n.type === 'option').map(h => h.node.props['value'])]).toEqual(['fc2-led-keys', 'fc2-led-keys', KEYS])
  })

  test('Add note on a reserved row: no draft strip, Text, Phase, Evidence; posts a note beside the row', async () => {
    v2Env()
    const l = mountLedger('&preset=flagged', () => ({ ok: true, replayed: false, decision: item('d_note') }))
    click(act(row(l.at(), 'd_res'), 'add-note'))
    const f = form(l.at())
    const labels = findAll(f, n => n.props['className'] === 'fc2-label').map(h => normText(h.node))
    expect([normText(get(f, n => n.type === 'h3')), normText(get(f, n => n.type === 'p'))]).toEqual(['Add note', 'This row is reserved, so a correction cannot close its finding. A note is recorded beside it.'])
    expect([labels, find(f, byAttr('data-action', 'draft-evidence')), normText(byClass(f, 'fc2-led-foot'))]).toEqual([['Text (required)', 'Phase (required)', 'Evidence'], null, 'Add note Cancel Nothing is recorded until you click Add note.'])
    change(named(f, 'why'), 'Reserved; recorded the context.')
    click(act(l.at(), 'save'))
    await settle()
    expect(postsTo(l.m, '/v2/trail/decisions')).toEqual([{ kind: 'note', why: 'Reserved; recorded the context.', phase: 'verify', workstream: WS, card_id: 't_1', repo: 'omnim-ai-factonio', confirmed: true, idempotency_key: expect.any(String) }])
    expect(env.notifications).toEqual([{ kind: 'success', message: 'Note added' }])
  })
})

describe('Draft from session', () => {
  test('in flight: the label stays with the Drafting mark, disabled and aria-busy; the form stays editable; only the draft request is sent', async () => {
    const gate = deferred<unknown>()
    const l = openEvidence(() => gate.promise)
    click(act(l.at(), 'draft-evidence'))
    click(act(l.at(), 'draft-evidence'))
    await settle()
    let tree = l.at()
    const btn = act(tree, 'draft-evidence')
    expect([normText(btn), btn.props['disabled'], btn.props['aria-busy']]).toEqual(['Draft from session', true, 'true'])
    expect(get(btn, byAttr('data-glyph', 'running')).props['aria-label']).toBe('Drafting')
    expect([normText(get(form(tree), byAttr('role', 'status'))), named(tree, 'why').props['disabled'], act(tree, 'save').props['disabled']]).toEqual(['Reading the Trail, card and session…', false, false])
    change(named(tree, 'why'), 'Typed while drafting.')
    expect([postsTo(l.m, '/v2/trail/evidence-draft'), postsTo(l.m, '/v2/trail/decisions')]).toEqual([[{ decision_id: 'd_fix' }], []])
    gate.resolve(draftRes())
    await settle()
    tree = l.at()
    expect([named(tree, 'why').props['value'], act(tree, 'draft-evidence').props['aria-busy'], postsTo(l.m, '/v2/trail/decisions')]).toEqual(['Typed while drafting.', 'false', []])
    expect(find(act(tree, 'draft-evidence'), byAttr('data-glyph', 'running'))).toBeNull()
  })

  test('drafted with a model: status, sources, filled rows with provenance, Text, Couldn\'t verify; saving records drafted_with', async () => {
    const l = openEvidence(() => draftRes())
    click(act(l.at(), 'draft-evidence'))
    await settle()
    let tree = l.at()
    const f = form(tree)
    const status = byClass(f, 'fc2-led-draft-status')
    expect([status.props['role'], (status.props['children'] as HostNode).type, normText(status)])
      .toEqual(['status', 'span', 'Drafted 2 rows with claude-haiku-4-5 . Check each one before you add the correction.'])
    expect(normText(get(status, n => n.type === 'code'))).toBe('claude-haiku-4-5')
    expect(normText(byClass(f, 'fc2-led-sources'))).toBe('Trail Card Session')
    expect(evInputs(f)).toEqual(['pr_number', '349', 'commit', '9c4e1a27d3b5'])
    const prov = findAll(f, byAttr('className', 'fc2-led-prov'))
    expect(prov.map(h => findAll(h.node, n => n.props['data-chip'] !== undefined).map(c => normText(c.node)))).toEqual([['Row evidence', 'high confidence'], ['Session', 'medium confidence']])
    expect(normText(must(prov[0]).node)).toBe('Drafted Row evidence merged_pr merged_pr: 349 high confidence')
    expect(normText(get(f, byAttr('className', 'fc2-led-unv-group')))).toBe('Couldn\'t verify CI run link — no run URL appears in any excerpt. Not added. Add a row yourself if you can confirm it.')
    expect(named(f, 'why').props['value']).toBe('PR #349 landed; the row recorded it under merged_pr.')
    // Editing a drafted row needs no confirmation.
    change(get(f, byAttr('aria-label', 'Evidence 2 value')), '9c4e1a27d3b5e0f4')
    click(act(l.at(), 'save'))
    await settle()
    tree = l.at()
    expect(postsTo(l.m, '/v2/trail/decisions')).toEqual([{
      kind: 'correction', why: 'PR #349 landed; the row recorded it under merged_pr.', phase: 'merge', workstream: WS, card_id: 't_1', repo: 'omnim-ai-factonio', supersedes_id: 'd_fix',
      evidence: { pr_number: '349', commit: '9c4e1a27d3b5e0f4', drafted_with: 'model:claude-haiku-4-5' }, confirmed: true, idempotency_key: expect.any(String),
    }])
    expect([find(tree, n => n.type === 'form'), env.notifications]).toEqual([null, [{ kind: 'success', message: 'Correction added' }]])
  })

  test('drafted from records only, unconfigured: the setup hint, a dashed unavailable source, drafted_with deterministic', async () => {
    const res = draftRes({ model: null, unverified: [], sources: [{ kind: 'trail', available: true, reason: null }, { kind: 'session', available: false, reason: 'no evidence model is set' }] })
    const l = openEvidence(() => res, { trail: page(ROWS, { evidence_draft: { model_configured: false } }) })
    let f = form(l.at())
    expect(normText(byClass(f, 'fc2-led-draft'))).toBe('Draft from session No evidence model is set, so a draft uses the Trail and the card only. Choose Factonio: Evidence in Agent settings ↗ to include the session.')
    click(act(f, 'open-evidence-model'))
    expect(env.navigations).toEqual(['/settings?tab=config:model&aux=factonio_evidence'])
    setLocation('#/factonio?tab=ledger&preset=flagged')
    click(act(l.at(), 'draft-evidence'))
    await settle()
    f = form(l.at())
    expect(normText(byClass(f, 'fc2-led-draft-status'))).toBe('Drafted 2 rows from records already on file. Check each one before you add the correction.')
    const dash = get(byClass(f, 'fc2-led-sources'), byAttr('data-source', 'session'))
    expect([normText(dash), find(dash, byAttr('data-glyph', 'dash')) !== null, find(f, byAttr('className', 'fc2-led-unv-group'))]).toEqual(['Session: no evidence model is set', true, null])
    click(act(l.at(), 'save'))
    await settle()
    expect(postsTo(l.m, '/v2/trail/decisions')[0]?.['evidence']).toEqual({ pr_number: '349', commit: '9c4e1a27d3b5', drafted_with: 'deterministic' })
  })

  test('partial and nothing_found say so; nothing found changes no row', async () => {
    let next = draftRes({ status: 'partial', model: null, sources: [{ kind: 'session', available: false, reason: 'the evidence model timed out' }] })
    const l = openEvidence(() => next)
    click(act(l.at(), 'draft-evidence'))
    await settle()
    expect([normText(byClass(form(l.at()), 'fc2-led-draft-status')), normText(byClass(form(l.at()), 'fc2-led-sources'))])
      .toEqual(['Partial draft: only records already on file were used. Check each one before you add the correction.', 'Session: the evidence model timed out'])
    click(act(l.at(), 'cancel'))
    click(act(l.at(), 'modal-discard'))
    next = draftRes({ status: 'nothing_found', model: null, unverified: [], draft: { kind: 'correction', phase: 'merge', why: 'Correction of Change landed: no checkable artifact was found on file.', evidence: [] } })
    click(act(row(l.at(), 'd_fix'), 'add-evidence'))
    change(get(l.at(), byAttr('aria-label', 'Evidence 1 key')), 'url')
    click(act(l.at(), 'draft-evidence'))
    await settle()
    const f = form(l.at())
    expect([normText(byClass(f, 'fc2-led-draft-status')), find(f, byAttr('className', 'fc2-led-sources')), evInputs(f), named(f, 'why').props['value']])
      .toEqual(['Nothing to propose: no pull request, commit or proof was found for this row. Add a row yourself if you have one.', null, ['url', ''], ''])
  })

  test('429 says another draft is in progress; another failure shows the served message; typed work is kept', async () => {
    let fail: () => unknown = () => { throw new Error('429: {"detail":{"code":"busy","message":"The evidence model is busy."}}') }
    const l = openEvidence(() => fail())
    change(named(l.at(), 'why'), 'Mine.')
    change(get(l.at(), byAttr('aria-label', 'Evidence 1 key')), 'pr_number')
    click(act(l.at(), 'draft-evidence'))
    await settle()
    const err = (tree: unknown) => normText(get(form(tree), byAttr('data-draft-error', 'true')))
    expect([err(l.at()), get(form(l.at()), byAttr('data-draft-error', 'true')).props['role']]).toEqual(['Another draft is in progress. Try again in a few seconds.', 'alert'])
    fail = () => { throw new Error('409: {"detail":{"code":"conflict","message":"This row is no longer flagged."}}') }
    click(act(l.at(), 'draft-evidence'))
    await settle()
    const tree = l.at()
    expect([err(tree), named(tree, 'why').props['value'], evInputs(tree), act(tree, 'draft-evidence').props['disabled'], postsTo(l.m, '/v2/trail/decisions')])
      .toEqual(['This row is no longer flagged.', 'Mine.', ['pr_number', ''], false, []])
  })

  test('a malformed answer applies nothing; a late answer after Cancel is dropped', async () => {
    const l = openEvidence(() => ({ status: 'drafted' }))
    click(act(l.at(), 'draft-evidence'))
    await settle()
    expect([normText(get(form(l.at()), byAttr('data-draft-error', 'true'))), evInputs(l.at())]).toEqual(['Factonio answered without a usable draft; add rows yourself or try again.', ['', '']])
    const gate = deferred<unknown>()
    const late = openEvidence(() => gate.promise)
    click(act(late.at(), 'draft-evidence'))
    click(act(late.at(), 'cancel'))
    gate.resolve(draftRes())
    await settle()
    click(act(row(late.at(), 'd_fix'), 'add-evidence'))
    expect([evInputs(late.at()), named(late.at(), 'why').props['value']]).toEqual([['', ''], ''])
  })

  /** Owner evidence typed, a draft in flight, then Save in flight; `settleDraft` answers the draft while Save is pending. */
  async function saveDuringDraft(settleDraft: (gate: ReturnType<typeof deferred<unknown>>) => void) {
    const gate = deferred<unknown>()
    const saving = deferred<unknown>()
    let saves = 0
    v2Env()
    const l = mountLedger('&preset=flagged', path => {
      if (path === '/v2/trail/evidence-draft') return gate.promise
      if (path === '/v2/trail/decisions') return ++saves === 1 ? saving.promise : { ok: true, replayed: false, decision: item('d_new', { flagged: false }) }
      return {}
    })
    click(act(row(l.at(), 'd_fix'), 'add-evidence'))
    change(named(l.at(), 'why'), 'Owner correction.')
    change(get(l.at(), byAttr('aria-label', 'Evidence 1 key')), 'url')
    change(get(l.at(), byAttr('aria-label', 'Evidence 1 value')), 'https://owner/proof')
    click(act(l.at(), 'draft-evidence'))
    await settle()
    click(act(l.at(), 'save'))
    await settle()
    const pending = l.at()
    // Save took over: the draft mark is gone and drafting cannot start beside the pending post.
    expect(find(act(pending, 'draft-evidence'), byAttr('data-glyph', 'running'))).toBeNull()
    expect([act(pending, 'save').props['disabled'], act(pending, 'draft-evidence').props['disabled'], act(pending, 'draft-evidence').props['aria-busy']]).toEqual([true, true, 'false'])
    settleDraft(gate)
    await settle()
    const after = l.at()
    expect([evInputs(after), named(after, 'why').props['value'], find(form(after), byAttr('data-draft-error', 'true')), find(form(after), byAttr('className', 'fc2-led-draft-status'))])
      .toEqual([['url', 'https://owner/proof'], 'Owner correction.', null, null])
    saving.reject(new Error('Network connection lost'))
    await settle()
    expect(normText(get(form(l.at()), n => n.props['role'] === 'alert' && n.props['data-draft-error'] === undefined))).toBe('Factonio could not be reached. Check that Hermes is running.')
    click(act(l.at(), 'save'))
    await settle()
    return postsTo(l.m, '/v2/trail/decisions')
  }

  test('a draft answering while Save is in flight never changes the posted body: an ambiguous failure retries it unchanged, same key', async () => {
    const posts = await saveDuringDraft(gate => gate.resolve(draftRes()))
    expect(posts.length).toBe(2)
    expect(posts[0]?.['evidence']).toEqual({ url: 'https://owner/proof' })
    expect(posts[1]).toEqual(must(posts[0]))
    expect(posts[1]?.['idempotency_key']).toBe(posts[0]?.['idempotency_key'])
  })

  test('a draft failing while Save is in flight shows no draft error and leaves the Save error and retry alone', async () => {
    const posts = await saveDuringDraft(gate => gate.reject(new Error('409: {"detail":{"code":"conflict","message":"This row is no longer flagged."}}')))
    expect([posts.length, posts[1]]).toEqual([2, must(posts[0])])
  })

  test('a key the owner typed while drafting keeps the owner\'s value: the proposal is skipped, said so, and Save posts the owner\'s', async () => {
    const gate = deferred<unknown>()
    const l = openEvidence(() => gate.promise)
    click(act(l.at(), 'draft-evidence'))
    await settle()
    change(get(l.at(), byAttr('aria-label', 'Evidence 1 key')), 'pr_number')
    change(get(l.at(), byAttr('aria-label', 'Evidence 1 value')), '777')
    gate.resolve(draftRes())
    await settle()
    const f = form(l.at())
    expect([evInputs(f), normText(byClass(f, 'fc2-led-draft-status'))])
      .toEqual([['pr_number', '777', 'commit', '9c4e1a27d3b5'], 'Drafted 1 row with claude-haiku-4-5 . Kept your pr_number. Check each one before you add the correction.'])
    click(act(l.at(), 'save'))
    await settle()
    expect(postsTo(l.m, '/v2/trail/decisions')[0]?.['evidence']).toEqual({ pr_number: '777', commit: '9c4e1a27d3b5', drafted_with: 'model:claude-haiku-4-5' })
  })

  test('a later answer without rows never repeats what an earlier draft kept', async () => {
    let next: unknown = draftRes()
    const l = openEvidence(() => next)
    change(get(l.at(), byAttr('aria-label', 'Evidence 1 key')), 'pr_number')
    change(get(l.at(), byAttr('aria-label', 'Evidence 1 value')), '777')
    click(act(l.at(), 'draft-evidence'))
    await settle()
    expect(normText(byClass(form(l.at()), 'fc2-led-draft-status'))).toContain('Kept your pr_number.')
    next = draftRes({ status: 'partial', draft: { kind: 'correction', phase: 'merge', why: 'x', evidence: [] } })
    click(act(l.at(), 'draft-evidence'))
    await settle()
    expect(normText(byClass(form(l.at()), 'fc2-led-draft-status'))).toBe('Partial draft: only records already on file were used. Check each one before you add the correction.')
  })

  test('drafting again keeps drafted rows the owner edited, before or during the request, and replaces only untouched ones', async () => {
    let next: () => unknown = () => draftRes()
    const l = openEvidence(() => next())
    click(act(l.at(), 'draft-evidence'))
    await settle()
    change(get(l.at(), byAttr('aria-label', 'Evidence 2 value')), 'owner-corrected-commit')
    const gate = deferred<unknown>()
    next = () => gate.promise
    click(act(l.at(), 'draft-evidence'))
    await settle()
    change(get(l.at(), byAttr('aria-label', 'Evidence 1 value')), '350')
    const res = draftRes()
    gate.resolve({ ...res, draft: { ...res.draft, evidence: [...res.draft.evidence, { key: 'url', value: 'https://x/pr/350', source: 'Card', ref: 'c', quote: 'pr/350', confidence: 'low' }] } })
    await settle()
    const f = form(l.at())
    expect(evInputs(f)).toEqual(['pr_number', '350', 'commit', 'owner-corrected-commit', 'url', 'https://x/pr/350'])
    expect(findAll(f, byAttr('className', 'fc2-led-prov-h')).map(h => normText(h.node))).toEqual(['Drafted, edited by you', 'Drafted, edited by you', 'Drafted'])
    expect(normText(byClass(f, 'fc2-led-draft-status'))).toContain('Drafted 1 row with claude-haiku-4-5 . Kept your pr_number, commit.')
    click(act(l.at(), 'save'))
    await settle()
    expect(postsTo(l.m, '/v2/trail/decisions')[0]?.['evidence']).toEqual({ pr_number: '350', commit: 'owner-corrected-commit', url: 'https://x/pr/350', drafted_with: 'model:claude-haiku-4-5' })
  })

  test('a deterministic retry beside an edited model row saves the model attribution; removing that row saves deterministic', async () => {
    const saveAfterRetry = async (removeEdited: boolean) => {
      let next = draftRes()
      const l = openEvidence(() => next)
      click(act(l.at(), 'draft-evidence'))
      await settle()
      change(get(l.at(), byAttr('aria-label', 'Evidence 2 value')), 'mine')
      const res = draftRes({ model: null })
      next = { ...res, draft: { ...res.draft, evidence: [{ key: 'url', value: 'https://x/pr/349', source: 'Card', ref: 'c', quote: 'pr/349', confidence: 'low' }] } }
      click(act(l.at(), 'draft-evidence'))
      await settle()
      expect(evInputs(l.at())).toEqual(['commit', 'mine', 'url', 'https://x/pr/349'])
      if (removeEdited) click(act(l.at(), 'ev-remove'))
      click(act(l.at(), 'save'))
      await settle()
      return postsTo(l.m, '/v2/trail/decisions')[0]?.['evidence']
    }
    expect(await saveAfterRetry(false)).toEqual({ commit: 'mine', url: 'https://x/pr/349', drafted_with: 'model:claude-haiku-4-5' })
    expect(await saveAfterRetry(true)).toEqual({ url: 'https://x/pr/349', drafted_with: 'deterministic' })
  })

  test('two rows with the same key are rejected on Save rather than one silently dropped', async () => {
    const l = openEvidence(() => draftRes())
    change(named(l.at(), 'why'), 'Mine.')
    change(get(l.at(), byAttr('aria-label', 'Evidence 1 key')), 'pr_number')
    change(get(l.at(), byAttr('aria-label', 'Evidence 1 value')), '777')
    click(act(l.at(), 'ev-add'))
    change(get(l.at(), byAttr('aria-label', 'Evidence 2 key')), ' pr_number')
    change(get(l.at(), byAttr('aria-label', 'Evidence 2 value')), '888')
    click(act(l.at(), 'save'))
    await settle()
    const tree = l.at()
    expect([normText(get(form(tree), byAttr('id', 'fc2-led-ev-err'))), postsTo(l.m, '/v2/trail/decisions')]).toEqual(['Two evidence rows use the key pr_number. Keep one.', []])
  })

  test('older gateway: no v2_evidence_draft, no finding_resolution, no evidence_keys: no strip, Add evidence, free-text keys', () => {
    const old = ROWS.map(r => { const o = { ...r } as Partial<LedgerItem>; delete o.finding_resolution; return o as LedgerItem })
    const taxonomy = { ...TAXONOMY } as Partial<typeof TAXONOMY>
    delete taxonomy.evidence_keys
    const tree0 = (() => { v2Env({ caps: CAPS.filter(c => c !== 'v2_evidence_draft'), trail: page(old.slice(0, 2), { evidence_draft: undefined as never }), taxonomy }); return mountLedger() })()
    click(act(row(tree0.at(), 'd_res'), 'add-evidence'))
    const f = form(tree0.at())
    expect([normText(get(f, n => n.type === 'h3')), find(f, byAttr('data-action', 'draft-evidence')), find(f, n => n.type === 'datalist'), get(f, byAttr('aria-label', 'Evidence 1 key')).props['list']])
      .toEqual(['Add evidence', null, null, undefined])
  })
})

describe('Unit 6 styles', () => {
  const unit6 = STYLES.split('\n').filter(l => /fc2-led-(finding|row\[data-composing|row > \.fc2-led-composer|draft|sources|ev-row\[data-drafted|prov|unv|foot)/.test(l))

  test('every new ledger class is styled with host tokens only: no colour literal, no motion', () => {
    const classes = ['fc2-led-finding', 'fc2-led-finding-text', 'fc2-led-draft', 'fc2-led-draft-status', 'fc2-led-sources', 'fc2-led-prov', 'fc2-led-prov-h', 'fc2-led-unv', 'fc2-led-unv-reason', 'fc2-led-foot']
    expect(classes.filter(c => !STYLES.includes(`.${c} `))).toEqual([])
    expect(unit6.filter(l => /#[0-9a-f]{3,8}\b|rgba?\(|hsla?\(|transition|animation|@keyframes/i.test(l))).toEqual([])
  })

  test('reduced motion and a paused renderer still disable transitions', () => {
    expect(STYLES).toMatch(/@media \(prefers-reduced-motion: reduce\) \{\s*:is\(\.fc2-page, [^}]*transition-duration: 0ms !important;/)
    expect(STYLES).toContain(':root[data-renderer-animations-paused] :is(.fc2-page, .fc2-beacon-wrap, .fc2-root) :is(*, *::before) { transition-duration: 0ms !important; }')
  })
})
