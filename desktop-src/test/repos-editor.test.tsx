// Registered Repositories on the /factonio page: the table, the full-width editor panel, draft
// tracking against background refreshes, the generated rebuild command, publish policy and rigor
// fields, plus the Decision Trail publish rows. Ported from the tests/test_desktop_plugin.py SMOKE
// `runReposScenarios`; pure-helper contracts the pure suites do not pin verbatim are kept here too.
import { afterEach, describe, expect, test } from 'bun:test'
import type { FakeEvent, Hit, HostNode, Mounted, QueryResult, RestHandler } from './harness'
import { byAttr, byCls, deferred, env, find, findAll, fire, get, keydown, makeEvent, mountPage, must, normText } from './harness'
import { formatRebuildCommand, parseRebuildCommand } from '../pure/rebuildCmd'
import { rebuildCommandView } from '../pure/repoCells'
import { describeSaveError, repoDraftChanges, seedRepoDraft, validateRepoDraft } from '../pure/repos'
import type { LooseRepoDraft, Repo, RepoDefaults } from '../types/domain'

type Rec = Record<string, unknown>

// --- fixtures ------------------------------------------------------------------------------------

const REPO_DEFAULTS: Rec = { merge_policy: 'auto', publish_policy: 'ask', max_retries: 3, design_provider: 'hermes', design_approval: 'ask' }
const R0: Rec = { slug: 'tozes-factonio', repo: 'tozes/factonio', forge: 'github', host: null, url: 'https://github.com/tozes/factonio', path: '/home/tozes/dev/factonio', default_branch: 'main', merge_policy: 'auto', publish_policy: 'auto', max_retries: 3, design_provider: null, design_approval: null, effective_design_provider: 'hermes', effective_design_approval: 'ask', resolved_design_provider: 'hermes', has_required_checks: false, models: {}, generated_rebuild_command: null }
const R1: Rec = { slug: 'acme-web-dashboard', repo: 'acme/web-dashboard', forge: 'github', host: null, url: 'https://github.com/acme/web-dashboard', path: '/home/tozes/workspace/projects/acme-web-dashboard', default_branch: 'develop', merge_policy: 'ask', publish_policy: 'ask', max_retries: 5, design_provider: 'hermes', design_approval: 'auto', effective_design_provider: 'hermes', effective_design_approval: 'auto', resolved_design_provider: 'hermes', has_required_checks: true, models: {}, generated_rebuild_command: ['bun', 'run', 'build:desktop'] }
const R2: Rec = { slug: 'acme-cli-tools', repo: 'acme/cli-tools', forge: 'github', host: null, url: 'https://github.com/acme/cli-tools', path: '/home/tozes/workspace/acme-cli-tools', default_branch: 'release/v2', merge_policy: 'auto', publish_policy: 'auto', max_retries: 2, design_provider: 'off', design_approval: null, effective_design_provider: 'off', effective_design_approval: 'ask', resolved_design_provider: 'off', has_required_checks: false, models: {} }
const REPOS = [R0, R1, R2]
const DATA: Rec = { repos: REPOS, defaults: REPO_DEFAULTS }
const withR0 = (patch: Rec): Rec => ({ repos: [{ ...R0, ...patch }, R1, R2], defaults: REPO_DEFAULTS })
const REFRESHED_PROVIDER: Rec = { merge_policy: 'ask', design_provider: 'hermes', effective_design_provider: 'hermes', resolved_design_provider: 'hermes' }

const RIGOR_DEFAULTS: Rec = { ...REPO_DEFAULTS, default_rigor: 'standard' }
const RG0: Rec = { ...R0, default_rigor: null, effective_default_rigor: 'standard' }
const RG1: Rec = { ...R1, default_rigor: 'high', effective_default_rigor: 'high' }
const RG2: Rec = { ...R2, default_rigor: 'standard', effective_default_rigor: 'standard' }
const RIGOR_DATA: Rec = { repos: [RG0, RG1, RG2], defaults: RIGOR_DEFAULTS }

const WHOLE = 'Must be a whole number, 1 or more.'
const RANGE = 'Must be 9007199254740991 or less.'
const STD_HINT = 'Single cross-model code check + behavior check.'
const NET_ALERT = 'Couldn’t save. Network error. Your changes are still here.'
const ALL_FIELDS = ['default_branch', 'merge_policy', 'merge_method', 'publish_policy', 'max_retries', 'design_provider', 'design_approval', 'default_rigor', 'generated_rebuild_command']

// Every Dashboard PATCH carries the explicit human confirmation the server requires.
const patch = (slug: string, body: Rec) => [{ path: `/repos/${slug}`, opts: { method: 'PATCH', body: { ...body, confirmed: true } } }]
const asRepo = (r: Rec) => r as Partial<Repo>
const asDefaults = (d: Rec) => d as RepoDefaults
const asDraft = (d: Rec) => d as LooseRepoDraft

afterEach(() => {
  env.queryData = {}
  env.notifications.length = 0
})

// --- tree readers --------------------------------------------------------------------------------

const clsOf = (n: HostNode): string => String(n.props['className'] ?? '')
const hasC = (c: string) => (n: HostNode): boolean => clsOf(n).split(/\s+/).includes(c)
const isCtl = (n: HostNode): boolean => n.type === 'input' || n.type === 'select'
const isNode = (v: unknown): v is HostNode => typeof v === 'object' && v !== null && 'props' in v
const pv = (n: HostNode | null, k: string): unknown => n?.props[k] ?? null
const kids = (n: HostNode): HostNode[] => [n.props['children']].flat(Infinity).filter(isNode)
const idText = (h: Hit | null) => (h === null ? null : { id: h.node.props['id'], text: normText(h.node) })
const TAG_RE = /^(fc-tag fc-tag--|fc-inh$)/

function selectOptions(ctl: HostNode, onlyDisabled: boolean): unknown[][] | null {
  if (ctl.type !== 'select') return null
  return findAll(ctl, n => n.type === 'option' && (!onlyDisabled || !!n.props['disabled'])).map(o => [o.node.props['value'], normText(o.node)])
}

function readField(f: HostNode) {
  const ctl = get(f, isCtl, 'control')
  const label = get(f, n => n.type === 'label', 'label')
  return {
    label: normText(label), labelFor: label.props['htmlFor'], id: String(ctl.props['id']), tag: ctl.type, type: pv(ctl, 'type'),
    value: ctl.props['value'], className: ctl.props['className'], placeholder: pv(ctl, 'placeholder'),
    spellCheck: pv(ctl, 'spellCheck'), autoComplete: pv(ctl, 'autoComplete'), invalid: pv(ctl, 'aria-invalid'),
    describedBy: ctl.props['aria-describedby'],
    err: idText(find(f, byCls('fc-field-err'))), hint: idText(find(f, byCls('fc-field-hint'))),
    options: selectOptions(ctl, false), disabledOptions: selectOptions(ctl, true),
  }
}
type FieldView = ReturnType<typeof readField>

function readFields(fs: HostNode): Record<string, FieldView> {
  const out: Record<string, FieldView> = {}
  for (const h of findAll(fs, byCls('fc-field'))) out[String(h.node.props['data-field'])] = readField(h.node)
  return out
}

function placement(tree: unknown, node: HostNode) {
  const sec = get(tree, hasC('fc-repos-sec'), 'repos section')
  const scroll = get(sec, hasC('fc-repos-scroll'), 'scroll container')
  const head = get(node, hasC('fc-repo-panel-h'), 'panel head')
  return {
    inScroll: find(scroll, x => x === node) !== null,
    sectionChild: [sec.props['children']].flat(Infinity).includes(node),
    kind: normText(get(head, hasC('fc-repo-panel-k'))), repo: normText(get(head, hasC('fc-repo-panel-t'))), cls: node.props['className'],
  }
}

const formBtn = (form: HostNode, action: string) => get(form, n => n.type === 'button' && n.props['data-action'] === action, action)

function readButtons(form: HostNode) {
  const cancel = formBtn(form, 'cancel-edit')
  const save = formBtn(form, 'save-repo')
  return {
    reset: normText(formBtn(form, 'reset-edit')),
    cancel: { disabled: !!cancel.props['disabled'], type: cancel.props['type'] },
    save: { label: normText(save), disabled: !!save.props['disabled'], type: save.props['type'], spin: find(save, byCls('fc-spin')) !== null },
  }
}

function editorView(tree: unknown, tr: HostNode) {
  const form = get(tr, n => n.type === 'form', 'form')
  const fs = get(form, n => n.type === 'fieldset', 'fieldset')
  const msg = get(form, byAttr('aria-live', 'polite'), 'message')
  const alert = find(form, byAttr('role', 'alert'))
  return {
    slug: tr.props['data-slug'], editing: tr.props['data-editing'], placement: placement(tree, tr),
    formId: form.props['id'], formLabel: form.props['aria-label'], noValidate: form.props['noValidate'], busy: pv(form, 'aria-busy'),
    formHead: { repo: normText(get(form, hasC('fc-repo-panel-t'))), kind: normText(get(form, hasC('fc-repo-panel-k'))) },
    identity: find(form, byCls('fc-ed-id')) !== null,
    fieldsetClass: fs.props['className'], fieldsetDisabled: !!fs.props['disabled'],
    fieldOrder: findAll(fs, byCls('fc-field')).map(h => h.node.props['data-field']),
    rows: findAll(fs, n => clsOf(n).startsWith('fc-ed-row ')).map(h => [h.node.props['className'], findAll(h.node, byCls('fc-field')).map(f => f.node.props['data-field'])]),
    fields: readFields(fs),
    msg: { text: normText(msg), className: msg.props['className'] },
    alert: alert === null ? null : normText(alert.node),
    ...readButtons(form),
  }
}
type EditorView = ReturnType<typeof editorView>

function readEditor(tree: unknown): EditorView | null {
  const tr = find(tree, hasC('fc-repo-ed'))
  return tr === null ? null : editorView(tree, tr.node)
}

const fieldOf = (ed: EditorView, name: string): FieldView => must(ed.fields[name], `field ${name}`)
const vals = (ed: EditorView): Rec => Object.fromEntries(Object.entries(ed.fields).map(([k, f]) => [k, f.value]))

const byField = (n: HostNode, f: string): HostNode | null => find(n, byAttr('data-field', f))?.node ?? null

function tagOf(td: HostNode | null) {
  const t = td === null ? null : find(td, n => TAG_RE.test(clsOf(n)))
  return t === null ? null : { cls: clsOf(t.node), text: normText(t.node), title: t.node.props['title'] }
}

function polOf(td: HostNode, f: string) {
  const p = byField(td, f)
  return {
    field: f, text: normText(p).replace(/^(merge|publish)\s*/, ''), pol: pv(p, 'data-pol'), title: pv(p, 'title'),
    tag: p !== null && find(p, n => clsOf(n).includes('fc-tag')) !== null,
  }
}

function editView(tr: HostNode) {
  const btn = get(tr, n => n.type === 'button' && n.props['data-action'] === 'edit-repo', 'Edit button')
  return {
    label: normText(btn), ariaLabel: btn.props['aria-label'], expanded: btn.props['aria-expanded'],
    controls: pv(btn, 'aria-controls'), active: pv(btn, 'data-active'), disabled: !!btn.props['disabled'],
  }
}

function rebuildCell(td: HostNode) {
  const c = get(td, n => n.type === 'span' && n.props['data-field'] === 'generated_rebuild_command', 'rebuild pill')
  return { tdField: td.props['data-field'], cls: c.props['className'], src: c.props['data-src'], title: c.props['title'], text: normText(c) }
}

function readRow(tr: HostNode) {
  const tds = kids(tr)
  const [name, branch, gates, design, , rebuild] = tds
  const rounds = byField(must(gates), 'max_retries')
  return {
    slug: tr.props['data-slug'], editing: pv(tr, 'data-editing'), cells: tds.length,
    repo: normText(get(must(name), byCls('fc-trunc fc-repo-name'))), path: get(must(name), byCls('fc-trunc fc-repo-path')).props['title'],
    branch: normText(branch), branchTitle: get(must(branch), n => n.type === 'span').props['title'],
    gatesField: must(gates).props['data-field'], merge: polOf(must(gates), 'merge_policy').text, mergeCell: polOf(must(gates), 'merge_policy'),
    publish: polOf(must(gates), 'publish_policy'),
    rounds: normText(rounds), roundsClass: pv(rounds, 'className'), roundsSrc: pv(rounds, 'data-src'),
    gateLabels: findAll(must(gates), byCls('fc-gate-k')).map(h => normText(h.node)),
    designField: must(design).props['data-field'], provider: tagOf(byField(must(design), 'design_provider')),
    approval: tagOf(byField(must(design), 'design_approval')), designText: normText(design),
    rebuild: rebuildCell(must(rebuild)), edit: editView(tr),
  }
}
type RowView = ReturnType<typeof readRow>

const isRepoRow = (n: HostNode): boolean => n.type === 'tr' && typeof n.props['data-slug'] === 'string' && !['fc-repo-ed', 'fc-au-row'].includes(clsOf(n))

function readRepos(tree: unknown) {
  const tbl = get(tree, n => n.type === 'table' && clsOf(n).includes('fc-repos'), 'repos table')
  const sec = get(tree, hasC('fc-repos-sec'), 'repos section')
  const wrap = find(tree, byCls('fc-repos-wrap'))
  const order = [
    ...findAll(get(tbl, n => n.type === 'tbody'), n => n.type === 'tr').map(h => `row:${String(h.node.props['data-slug'])}`),
    ...findAll(sec, hasC('fc-repo-panel')).map(h => `${String(h.node.props['data-panel'])}:${String(h.node.props['data-slug'])}`),
  ]
  return {
    tableClass: tbl.props['className'], wrapped: wrap !== null && find(wrap.node, n => n === tbl) !== null,
    cols: findAll(tbl, n => n.type === 'col').map(h => h.node.props['className']),
    headers: findAll(get(tbl, n => n.type === 'thead'), n => n.type === 'th').map(h => ({ text: normText(h.node), className: pv(h.node, 'className') })),
    rows: findAll(tbl, isRepoRow).map(h => readRow(h.node)),
    order,
  }
}

const rowsBySlug = (rows: readonly RowView[]): Record<string, RowView> => Object.fromEntries(rows.map(r => [String(r.slug), r]))
const rowOf = (rows: Record<string, RowView>, slug: string): RowView => must(rows[slug], `row ${slug}`)

function readRigorCells(tree: unknown) {
  const out: Record<string, unknown> = {}
  for (const tr of findAll(tree, isRepoRow)) {
    const td = get(tr.node, n => n.type === 'td' && n.props['data-field'] === 'default_rigor', 'rigor cell')
    const t = get(td, n => TAG_RE.test(clsOf(n)), 'rigor tag')
    out[String(tr.node.props['data-slug'])] = { cls: clsOf(t), text: normText(t), title: t.props['title'], rigor: pv(t, 'data-rigor'), glyph: find(t, n => n.type === 'svg') !== null }
  }
  return out
}

const subsOf = (tree: unknown): string[] => findAll(get(tree, byCls('fc-sec fc-repos-sec')), byCls('fc-sec-sub')).map(h => normText(h.node))

// --- driver --------------------------------------------------------------------------------------

const formOf = (tree: unknown): HostNode => get(tree, n => n.type === 'form', 'form')

/** The /factonio Repositories tab with a swappable REST handler and a refreshable `repos` query. */
class ReposUi {
  readonly m: Mounted
  readonly refetches: number[] = []
  tree: unknown = null
  private impl: RestHandler = () => ({ ok: true })

  constructor(data: Rec, tab = 'repositories') {
    this.setData(data)
    this.m = mountPage(tab, { rest: (p, o) => this.impl(p, o) })
    this.render()
  }

  setData(data: Rec): void {
    const answer = { data, isLoading: false, isError: false, refetch: () => { this.refetches.push(1) } }
    env.queryData['repos'] = answer as QueryResult
  }

  render(): unknown {
    this.tree = this.m.render()
    return this.tree
  }

  refresh(data: Rec): void {
    this.setData(data)
    this.render()
  }

  setRest(fn: RestHandler): void { this.impl = fn }

  editHit(repo: string): Hit {
    return must(find(this.tree, n => n.type === 'button' && n.props['data-action'] === 'edit-repo' && n.props['aria-label'] === `Edit ${repo}`), `Edit ${repo}`)
  }

  toggle(repo: string): void {
    fire(this.editHit(repo))
    this.render()
  }

  /** Change one or more controls on the current tree, then re-render once. */
  set(...pairs: [string, unknown][]): void {
    for (const [field, value] of pairs) {
      const ctl = get(this.tree, n => isCtl(n) && n.props['name'] === field, field)
      const onChange = ctl.props['onChange'] as (e: { target: { value: unknown } }) => void
      onChange({ target: { value } })
    }
    this.render()
  }

  submitPending(): Promise<unknown> {
    const onSubmit = formOf(this.tree).props['onSubmit'] as (e: FakeEvent) => unknown
    return Promise.resolve(onSubmit(makeEvent()))
  }

  async submit(): Promise<void> {
    await this.submitPending()
    this.render()
  }

  key(k: string): void {
    keydown(formOf(this.tree), k)
    this.render()
  }

  clickForm(action: string): void {
    fire(must(find(formOf(this.tree), n => n.type === 'button' && n.props['data-action'] === action), action))
    this.render()
  }

  ed(): EditorView { return must(readEditor(this.tree), 'editor') }
  editor(): EditorView | null { return readEditor(this.tree) }
  table() { return readRepos(this.tree) }
  rests() { return [...this.m.rests] }
}

const openOn = (repo: string, data: Rec = DATA): ReposUi => {
  const ui = new ReposUi(data)
  ui.toggle(repo)
  return ui
}

// --- pure contracts (exact SMOKE case tables) ------------------------------------------------------

describe('repository draft helpers (SMOKE case tables)', () => {
  const branchMsg = (b: unknown) => validateRepoDraft({ default_branch: b, max_retries: '3' }).default_branch ?? null
  const roundsMsg = (n: unknown) => validateRepoDraft({ default_branch: 'main', max_retries: n }).max_retries ?? null
  const keys = (b: unknown, n: unknown) => Object.keys(validateRepoDraft({ default_branch: b, max_retries: n }))

  test('validateRepoDraft: valid drafts, branch messages and whole-number rounds', () => {
    expect([['main', '3'], ['  feature/x  ', ' 2 '], ['release/v2', 1], ['a.b', '10'], ['x', 99]].map(([b, n]) => keys(b, n))).toEqual([[], [], [], [], []])
    const branch = { empty: '', blank: '   ', null: null, space: 'feat x', tab: 'feat\tx', dots: 'feature..bad', dash: '-main', ctrl: 'ma\u0001in', del: 'ma\u007fin' }
    expect(Object.fromEntries(Object.entries(branch).map(([k, b]) => [k, branchMsg(b)]))).toEqual({
      empty: 'Branch is required.', blank: 'Branch is required.', null: 'Branch is required.',
      space: 'Branch can’t contain spaces.', tab: 'Branch can’t contain spaces.', dots: 'Branch can’t contain “..”.',
      dash: 'Branch can’t start with “-”.', ctrl: 'Branch has invalid characters.', del: 'Branch has invalid characters.',
    })
    for (const n of ['0', '-1', '1.5', 2.5, 0, 'abc', '', null, true, '+3', '1e2', Infinity, NaN, '000']) expect([n, roundsMsg(n)]).toEqual([n, WHOLE])
  })

  test('validateRepoDraft rejects unsafe max_retries and accepts MAX_SAFE_INTEGER', () => {
    for (const n of ['9007199254740992', '9007199254740993', '9'.repeat(309), 9007199254740992, 1e300]) expect([n, roundsMsg(n)]).toEqual([n, RANGE])
    for (const n of ['9007199254740991', Number.MAX_SAFE_INTEGER, '0009007199254740991', '007']) expect(keys('main', n)).toEqual([])
  })

  test('repoDraftChanges sends only explicit edits against the live repo', () => {
    const live = asRepo({ ...R0, merge_policy: 'ask', design_provider: 'hermes' })
    expect(repoDraftChanges({ default_branch: 'user-feature' }, live, null)).toEqual({ default_branch: 'user-feature' })
    expect(repoDraftChanges({ merge_policy: 'auto', design_provider: '' }, live, null)).toEqual({ merge_policy: 'auto', design_provider: null })
    expect(repoDraftChanges({ merge_policy: 'ask', design_provider: 'hermes', default_branch: ' main ', max_retries: '003' }, live, null)).toEqual({})
    expect(repoDraftChanges({}, live, null)).toEqual({})
    // Trimmed branch equal to the original is not a change; "" -> null; rounds -> Number.
    expect(repoDraftChanges({ default_branch: ' main ', merge_policy: 'ask', max_retries: '7', design_provider: '', design_approval: 'auto' }, asRepo(R1), null))
      .toEqual({ default_branch: 'main', max_retries: 7, design_provider: null })
  })

  test('describeSaveError parses IPC, plain, pydantic, bodiless and network errors', () => {
    expect(describeSaveError(new Error('Error invoking remote method \'hermes:api\': Error: 422: {"detail":"max_retries must be >= 1"}'))).toEqual({ status: 422, detail: 'max_retries must be >= 1' })
    expect(describeSaveError(new Error('404: {"detail":"Repository \'x\' is not registered."}'))).toEqual({ status: 404, detail: 'Repository \'x\' is not registered.' })
    expect(describeSaveError(new Error('422: {"detail":[{"msg":"field required"},{"msg":"bad"}]}'))).toEqual({ status: 422, detail: 'field required; bad' })
    expect(describeSaveError(Object.assign(new Error('boom'), { statusCode: 500 }))).toEqual({ status: 500, detail: 'HTTP 500' })
    expect(describeSaveError(new Error('fetch failed: connect ECONNREFUSED 127.0.0.1:9119')).status).toBeNull()
  })

  test('rebuild command parse / format / view', () => {
    const parsed = ['bun run build:desktop', 'make --flag="a b"', "echo 'it'\\''s'", '   ', 'make "x', 'make \\', 'make ""', '-x', 'make a\u0001b'].map(t => parseRebuildCommand(t))
    expect(parsed).toEqual([
      { ok: true, argv: ['bun', 'run', 'build:desktop'] }, { ok: true, argv: ['make', '--flag=a b'] }, { ok: true, argv: ['echo', "it's"] },
      { ok: true, argv: null }, { ok: false, error: 'Unclosed double quote.' }, { ok: false, error: 'Trailing backslash.' },
      { ok: false, error: 'Arguments can’t be blank.' }, { ok: false, error: 'The program can’t start with “-”.' }, { ok: false, error: 'Command has invalid characters.' },
    ])
    expect([['bun', 'run', 'build:desktop'], ['make', 'a b'], ['echo', "it's"], null, [], ['-x'], 'bun'].map(a => formatRebuildCommand(a)))
      .toEqual(['bun run build:desktop', "make 'a b'", "echo 'it'\\''s'", '', '', '', ''])
    const views = [R1, R0, R2].map(r => rebuildCommandView(asRepo(r)))
    expect(views.map(v => v.configured)).toEqual([true, false, false])
    expect(views[0]?.text).toBe('bun run build:desktop')
  })

  test('publish policy seeds: null is unknown, omitted inherits the global default', () => {
    const { publish_policy: _omit, ...legacy } = R2
    const seed = (r: Rec, d?: Rec) => seedRepoDraft(asRepo(r), d === undefined ? undefined : asDefaults(d)).publish_policy
    expect(repoDraftChanges({ publish_policy: 'auto' }, asRepo(R1), null)).toEqual({ publish_policy: 'auto' })
    expect([seed({ ...R2, publish_policy: undefined }), seed({ ...R2, publish_policy: null })]).toEqual(['auto', ''])
    expect(repoDraftChanges({ publish_policy: 'auto' }, asRepo({ ...R2, publish_policy: null }), null)).toEqual({ publish_policy: 'auto' })
    expect({
      omittedNoDefaults: seed(legacy), omittedDefaultAsk: seed(legacy, { publish_policy: 'ask' }), omittedDefaultNull: seed(legacy, { publish_policy: null }),
      omittedDefaultBogus: seed(legacy, { publish_policy: 'bogus' }), nullWithDefaultAuto: seed({ ...R2, publish_policy: null }, { publish_policy: 'auto' }),
      bogus: seed({ ...R2, publish_policy: 'bogus' }, { publish_policy: 'auto' }), explicitAsk: seed({ ...R2, publish_policy: 'ask' }, { publish_policy: 'auto' }),
    }).toEqual({ omittedNoDefaults: 'auto', omittedDefaultAsk: 'ask', omittedDefaultNull: '', omittedDefaultBogus: '', nullWithDefaultAuto: '', bogus: '', explicitAsk: 'ask' })
    expect(repoDraftChanges({ default_branch: 'main' }, asRepo(legacy), asDefaults({ publish_policy: 'auto' }))).toEqual({ default_branch: 'main' })
  })

  test('default_rigor changes: "" -> null, equal-to-live is not sent', () => {
    expect(repoDraftChanges(asDraft({ default_rigor: 'high' }), asRepo(RG0), null)).toEqual({ default_rigor: 'high' })
    expect(repoDraftChanges(asDraft({ default_rigor: '' }), asRepo(RG1), null)).toEqual({ default_rigor: null })
    expect(repoDraftChanges(asDraft({ merge_policy: 'ask' }), asRepo(RG1), null)).toEqual({})
    expect(repoDraftChanges(asDraft({ default_rigor: 'high' }), asRepo(RG1), null)).toEqual({})
  })
})

// --- table ---------------------------------------------------------------------------------------

describe('Registered repositories table', () => {
  test('empty state keeps the heading and the empty state only', () => {
    const ui = new ReposUi({ repos: [], defaults: REPO_DEFAULTS })
    const block = get(ui.tree, n => n.props['className'] === 'fc-sec' && find(n, x => x.type === 'h2' && normText(x) === 'Registered repositories') !== null, 'repos block')
    const t = normText(block)
    expect(t).toContain('Registered repositories')
    expect(t).toContain('No repositories registered')
    expect(t).toContain('hermes factonio add owner/repo')
    expect(t).not.toContain('Global defaults')
    expect(find(ui.tree, n => n.type === 'table' && clsOf(n).includes('fc-repos'))).toBeNull()
    expect(find(block, byCls('fc-legend'))).toBeNull()
    expect(find(block, byCls('fc-sec-sub'))).toBeNull()
  })

  test('layout, headers, defaults line and legend', () => {
    const ui = new ReposUi(DATA)
    const head = get(ui.tree, byCls('fc-sec fc-repos-sec'), 'repos section')
    const legend = get(head, byCls('fc-legend'))
    const r = ui.table()
    expect(normText(get(head, n => n.type === 'h2'))).toBe('Registered repositories')
    // One concise global-defaults line replaces the 3-line prose block.
    expect(subsOf(ui.tree)).toEqual(['Global defaults: merge auto · publish ask · 3 retries · design hermes (ask) · rigor standard'])
    expect(r.wrapped).toBe(true)
    expect(normText(legend)).toBe('override inherited')
    // Inherited defaults are quiet borderless text; overrides are solid pills.
    expect(findAll(legend, n => /^(fc-tag |fc-inh$)/.test(clsOf(n))).map(h => h.node.props['className'])).toEqual(['fc-tag fc-tag--set', 'fc-inh'])
    expect(r.tableClass).toBe('fc-table fc-repos')
    expect(r.cols).toEqual(['fc-col-repo', 'fc-col-branch', 'fc-col-gates', 'fc-col-design', 'fc-col-rigor', 'fc-col-rebuild', 'fc-col-act'])
    expect(r.headers.map(h => h.text)).toEqual(['Repository', 'Branch', 'Merge Gate', 'Design', 'Rigor', 'Rebuild', 'Harness and actions'])
    expect([r.headers[5]?.className, r.headers[6]?.className]).toEqual([null, 'fc-act'])
    expect(r.order).toEqual(['row:tozes-factonio', 'row:acme-web-dashboard', 'row:acme-cli-tools'])
    expect(ui.editor()).toBeNull()
    // No Add / Remove controls: an older backend without `harness` keeps Audit + Edit per row.
    expect(findAll(head, n => n.type === 'button').map(h => normText(h.node))).toEqual(['Audit', 'Edit', 'Audit', 'Edit', 'Audit', 'Edit'])
  })

  test('rows show every parameter, inherited vs override', () => {
    const rows = rowsBySlug(new ReposUi(DATA).table().rows)
    const a = rowOf(rows, 'tozes-factonio')
    expect([a.repo, a.path, a.branch, a.merge, a.rounds]).toEqual(['tozes/factonio', '/home/tozes/dev/factonio', 'main', 'auto', '3 (inherited)'])
    // A retry limit equal to the global default reads as inherited quiet text.
    expect([a.gatesField, a.designField, a.roundsClass, a.roundsSrc]).toEqual(['gates', 'design', 'fc-inh', 'inherit'])
    expect([a.gateLabels, a.branchTitle, a.cells]).toEqual([['Merge', 'Publish', 'Retries'], 'main', 7])
    expect(a.provider).toEqual({ cls: 'fc-inh', text: 'hermes (inherited)', title: 'Inherited from global default; resolves to hermes' })
    expect(a.approval).toEqual({ cls: 'fc-inh', text: 'ask (inherited)', title: 'Inherited from global default' })
    expect(a.mergeCell).toEqual({ field: 'merge_policy', text: 'auto', pol: 'auto', title: 'auto: merges automatically', tag: false })
    expect(a.publish).toEqual({ field: 'publish_policy', text: 'auto', pol: 'auto', title: 'auto: publishes automatically', tag: false })
    const b = rowOf(rows, 'acme-web-dashboard')
    expect(b.mergeCell).toEqual({ field: 'merge_policy', text: 'ask', pol: 'ask', title: 'ask: waits for your approval to merge', tag: false })
    expect(b.publish).toEqual({ field: 'publish_policy', text: 'ask', pol: 'ask', title: 'ask: waits for your approval to publish', tag: false })
    expect([b.rounds, b.roundsClass, b.roundsSrc]).toEqual(['5', 'fc-tag fc-tag--set', 'set'])
    expect(b.provider).toEqual({ cls: 'fc-tag fc-tag--set', text: 'hermes', title: 'Repository override' })
    expect(b.approval).toEqual({ cls: 'fc-tag fc-tag--set', text: 'auto', title: 'Repository override' })
    // An explicit Design off collapses to one solid `Design: off` override pill (approval is moot).
    const c = rowOf(rows, 'acme-cli-tools')
    expect(c.provider).toEqual({ cls: 'fc-tag fc-tag--set', text: 'Design: off', title: 'Design phase skipped (repository override)' })
    expect([c.approval, c.designText, c.rounds, c.roundsSrc]).toEqual([null, 'Design: off', '2', 'set'])
    for (const row of Object.values(rows)) {
      expect(row.edit).toEqual({ label: 'Edit', ariaLabel: `Edit ${row.repo}`, expanded: 'false', controls: null, active: null, disabled: false })
      expect(row.editing).toBeNull()
    }
  })

  test('Rebuild column: configured pill vs quiet not-configured dash', () => {
    const rows = rowsBySlug(new ReposUi(DATA).table().rows)
    expect(rowOf(rows, 'acme-web-dashboard').rebuild).toEqual({
      tdField: 'generated_rebuild_command', cls: 'fc-tag fc-tag--set', src: 'set',
      title: 'Generated rebuild command (run without a shell): bun run build:desktop', text: 'bun run build:desktop',
    })
    const off = { tdField: 'generated_rebuild_command', cls: 'fc-inh', src: 'off', title: 'No generated rebuild command configured', text: '— (not configured)' }
    // Unset (null) and omitted by an older backend both read as a quiet `—`.
    expect(rowOf(rows, 'tozes-factonio').rebuild).toEqual(off)
    expect(rowOf(rows, 'acme-cli-tools').rebuild).toEqual(off)
  })
})

// --- editor lifecycle ----------------------------------------------------------------------------

const IPC_422 = 'Error invoking remote method \'hermes:api\': Error: 422: {"detail":"Invalid default_branch \'develop\'."}'

/** The tozes/factonio edit → validate → fix → save (422, network, success) chain. */
async function runLifecycle() {
  const ui = new ReposUi(DATA)
  ui.toggle('tozes/factonio')
  const opened = { table: ui.table(), editor: ui.ed(), focus: [...ui.m.focusLog] }
  ui.set(['design_provider', 'claude-design'])
  const providerClaude = ui.ed()
  ui.set(['design_provider', 'off'])
  const providerOff = fieldOf(ui.ed(), 'design_provider').hint
  ui.set(['design_provider', 'auto'])
  const providerAuto = fieldOf(ui.ed(), 'design_provider').hint
  ui.set(['design_provider', ''])
  const providerInherit = ui.ed()
  ui.set(['default_branch', 'feature..bad'], ['max_retries', '0'])
  const dirtyInvalid = ui.ed()
  ui.m.focusLog.length = 0
  await ui.submit()
  const invalidSubmit = { editor: ui.ed(), rests: ui.rests(), focus: [...ui.m.focusLog] }
  ui.set(['default_branch', ' develop '])
  const liveFixBranch = ui.ed()
  ui.set(['max_retries', '4'], ['design_provider', 'hermes'])
  const allFixed = ui.ed()
  return { ui, opened, providerClaude, providerOff, providerAuto, providerInherit, dirtyInvalid, invalidSubmit, liveFixBranch, allFixed }
}

async function runSaves() {
  const L = await runLifecycle()
  const { ui } = L
  const d = deferred<unknown>()
  ui.setRest(() => d.promise)
  const p1 = ui.submitPending()
  ui.render()
  const saving = { editor: ui.ed(), table: ui.table(), rests: ui.rests() }
  ui.key('Escape')
  const escapeWhileSaving = ui.editor() !== null
  d.reject(new Error(IPC_422))
  await p1
  ui.render()
  const apiError = { editor: ui.ed(), table: ui.table(), notifications: [...env.notifications], invalidations: [...ui.m.client.invalidated] }
  ui.setRest(() => Promise.reject(new Error('fetch failed')))
  await ui.submit()
  const networkError = ui.ed()
  env.notifications.length = 0
  ui.m.focusLog.length = 0
  ui.setRest(() => Promise.resolve({ ok: true, repo: { ...R0, default_branch: 'develop' } }))
  await ui.submit()
  const saved = { editor: ui.editor(), table: ui.table(), notifications: [...env.notifications], invalidations: [...ui.m.client.invalidated], rests: ui.rests(), focus: [...ui.m.focusLog], refetches: ui.refetches.length }
  return { saving, escapeWhileSaving, apiError, networkError, saved }
}

describe('repository editor lifecycle', () => {
  test('opens beneath the row as a labelled full-width panel with focus on Default branch', async () => {
    const { opened: o } = await runLifecycle()
    const ed = o.editor
    expect(o.table.order).toEqual(['row:tozes-factonio', 'row:acme-web-dashboard', 'row:acme-cli-tools', 'editor:tozes-factonio'])
    const row = must(o.table.rows[0])
    expect([row.editing, row.edit.expanded, row.edit.active, row.edit.controls]).toEqual(['true', 'true', 'true', ed.formId])
    // The row's Edit button reads Close while its editor is open.
    expect(row.edit.label).toBe('Close')
    expect(ed.editing).toBe('true')
    // Full-width panel after the scroll container, labelled with its repository; never a table row.
    expect(ed.placement).toEqual({ inScroll: false, sectionChild: true, kind: 'Edit settings', repo: 'tozes/factonio', cls: 'fc-repo-panel fc-repo-ed' })
    expect(ed.formLabel).toBe('Edit settings for tozes/factonio')
    expect(ed.formHead).toEqual({ repo: 'tozes/factonio', kind: 'Edit settings' })
    expect([ed.noValidate, ed.identity, ed.reset]).toEqual([true, false, 'Discard edits'])
    // Semantic rows: policy (5), design + rigor (3), then the full-width rebuild command.
    expect(ed.rows).toEqual([
      ['fc-ed-row fc-ed-row--5', ['default_branch', 'merge_policy', 'merge_method', 'publish_policy', 'max_retries']],
      ['fc-ed-row fc-ed-row--3', ['design_provider', 'design_approval', 'default_rigor']],
      ['fc-ed-row fc-ed-row--1', ['generated_rebuild_command']],
    ])
    expect([ed.fieldsetClass, ed.fieldOrder]).toEqual(['fc-ed-grid', ALL_FIELDS])
    expect(vals(ed)).toEqual({ default_branch: 'main', merge_policy: 'auto', merge_method: '', publish_policy: 'auto', max_retries: '3', design_provider: '', design_approval: '', default_rigor: '', generated_rebuild_command: '' })
    for (const f of Object.values(ed.fields)) {
      expect(f.labelFor).toBe(f.id)
      expect(f.describedBy).toBe(must(f.hint).id)
      expect(f.invalid).toBeNull()
    }
    expect(fieldOf(ed, 'max_retries').type).toBe('number')
    expect(fieldOf(ed, 'design_provider').options).toEqual([['', 'Inherit (hermes)'], ['hermes', 'hermes'], ['claude-design', 'claude-design'], ['off', 'off']])
    expect(fieldOf(ed, 'design_approval').options).toEqual([['', 'Inherit (ask)'], ['ask', 'ask'], ['auto', 'auto']])
    expect(fieldOf(ed, 'design_provider').hint?.text).toBe('Currently resolves to hermes .')
    // Focus moves to the Default branch input; Save disabled until dirty.
    expect(o.focus).toEqual([fieldOf(ed, 'default_branch').id])
    expect(ed.save).toEqual({ label: 'Save changes', disabled: true, type: 'submit', spin: false })
    expect(ed.cancel).toEqual({ disabled: false, type: 'button' })
    expect(ed.msg).toEqual({ text: '', className: 'fc-ed-msg' })
  })

  test('dirty tracking and Design provider hints', async () => {
    const L = await runLifecycle()
    expect(L.providerClaude.msg.text).toBe('1 unsaved change · design provider')
    expect(L.providerClaude.save.disabled).toBe(false)
    expect(fieldOf(L.providerClaude, 'design_provider').hint?.text).toBe('Resolves to claude-design (overrides global hermes ).')
    expect(L.providerOff?.text).toBe('Design phase is skipped.')
    expect(L.providerAuto?.text).toBe('Legacy auto resolves to hermes .')
    // Reverting to the original value clears the dirty state.
    expect([L.providerInherit.msg.text, L.providerInherit.save.disabled]).toEqual(['', true])
    expect(L.dirtyInvalid.msg.text).toBe('2 unsaved changes · default branch, max retries')
    expect(L.allFixed.msg.text).toBe('3 unsaved changes · default branch, max retries, design provider')
  })

  test('validation blocks the PATCH, focuses the first invalid field and re-validates live', async () => {
    const L = await runLifecycle()
    const inv = L.invalidSubmit
    expect(inv.rests).toEqual([])
    const b = fieldOf(inv.editor, 'default_branch')
    const n = fieldOf(inv.editor, 'max_retries')
    expect([b.invalid, b.describedBy, b.err?.text, b.hint]).toEqual(['true', b.err?.id, 'Branch can’t contain “..”.', null])
    expect([n.invalid, n.err?.text]).toEqual(['true', WHOLE])
    expect(inv.editor.msg).toEqual({ text: 'Fix 2 fields to save.', className: 'fc-ed-msg fc-ed-msg--err' })
    expect(inv.focus).toEqual([b.id])
    expect(b.value).toBe('feature..bad')
    expect(fieldOf(L.liveFixBranch, 'default_branch').invalid).toBeNull()
    expect(fieldOf(L.liveFixBranch, 'max_retries').invalid).toBe('true')
    expect(L.liveFixBranch.msg.text).toBe('Fix 1 field to save.')
    expect(fieldOf(L.allFixed, 'max_retries').invalid).toBeNull()
  })

  test('saving state: PATCH body, busy form, disabled rows, Escape ignored', async () => {
    const S = await runSaves()
    expect(S.saving.rests).toEqual(patch('tozes-factonio', { default_branch: 'develop', max_retries: 4, design_provider: 'hermes' }))
    const ed = S.saving.editor
    expect([ed.busy, ed.fieldsetDisabled, ed.cancel.disabled]).toEqual(['true', true, true])
    expect(ed.save).toEqual({ label: 'Saving…', disabled: true, type: 'submit', spin: true })
    expect(ed.msg.text).toBe('Saving 3 changes…')
    expect(S.saving.table.rows.map(r => r.edit.disabled)).toEqual([true, true, true])
    expect(S.escapeWhileSaving).toBe(true)
  })

  test('API and network errors preserve the draft for retry', async () => {
    const S = await runSaves()
    const ed = S.apiError.editor
    expect(ed.alert).toBe('Couldn’t save (422). Invalid default_branch \'develop\'. Your changes are still here.')
    expect([ed.save.label, ed.save.disabled, ed.busy, ed.fieldsetDisabled]).toEqual(['Retry save', false, null, false])
    expect(vals(ed)).toEqual({ default_branch: ' develop ', merge_policy: 'auto', merge_method: '', publish_policy: 'auto', max_retries: '4', design_provider: 'hermes', design_approval: '', default_rigor: '', generated_rebuild_command: '' })
    expect([S.apiError.notifications, S.apiError.invalidations]).toEqual([[], []])
    expect(S.apiError.table.rows[0]?.edit.disabled).toBe(false)
    expect(S.networkError.alert).toBe(NET_ALERT)
    expect(S.networkError.save.label).toBe('Retry save')
    expect(vals(S.networkError)['max_retries']).toBe('4')
  })

  test('a successful save closes, invalidates repos, notifies and returns focus to Edit', async () => {
    const s = (await runSaves()).saved
    expect(s.editor).toBeNull()
    expect(s.invalidations).toEqual(['factonio/repos'])
    expect(s.refetches).toBe(0)
    expect(s.notifications).toEqual([{ kind: 'info', message: 'Saved settings for tozes/factonio' }])
    expect(s.focus).toEqual(['Edit tozes/factonio'])
    expect(s.table.rows[0]?.edit.expanded).toBe('false')
    // 422, network error, success.
    expect(s.rests.length).toBe(3)
  })

  test('single-flight: a double submit, Cancel, Discard and Escape before the busy re-render are ignored', async () => {
    const ui = openOn('tozes/factonio')
    ui.set(['default_branch', 'develop'])
    const d = deferred<unknown>()
    ui.setRest(() => d.promise)
    const stale = formOf(ui.tree)
    const pending = [ui.submitPending(), ui.submitPending()]
    for (const action of ['cancel-edit', 'reset-edit']) (formBtn(stale, action).props['onClick'] as () => void)()
    const esc = keydown(stale, 'Escape')
    ui.render()
    expect([ui.rests().length, esc.prevented, vals(ui.ed())['default_branch']]).toEqual([1, false, 'develop'])
    d.resolve({ ok: true })
    await Promise.all(pending)
    ui.render()
    expect([ui.rests(), ui.editor()]).toEqual([patch('tozes-factonio', { default_branch: 'develop' }), null])
  })

  test('clearing overrides PATCHes null and falls back to refetch without invalidateQueries', async () => {
    const ui = new ReposUi(DATA)
    Reflect.deleteProperty(ui.m.client, 'invalidateQueries')
    ui.toggle('acme/web-dashboard')
    expect(vals(ui.ed())['design_provider']).toBe('hermes')
    ui.set(['design_provider', ''], ['design_approval', ''])
    expect(ui.ed().msg.text).toBe('2 unsaved changes · design provider, design approval')
    expect(fieldOf(ui.ed(), 'design_provider').hint?.text).toBe('Currently resolves to hermes .')
    env.notifications.length = 0
    await ui.submit()
    expect(ui.rests()).toEqual(patch('acme-web-dashboard', { design_provider: null, design_approval: null }))
    expect(ui.refetches.length).toBe(1)
    expect(ui.editor()).toBeNull()
    expect(env.notifications).toEqual([{ kind: 'info', message: 'Saved settings for acme/web-dashboard' }])
  })

  test('Cancel and Escape discard edits; one editor at a time; Edit toggles closed', () => {
    const ui = openOn('acme/cli-tools')
    const provider = fieldOf(ui.ed(), 'design_provider')
    expect([provider.value, provider.hint?.text]).toEqual(['off', 'Design phase is skipped.'])
    ui.set(['default_branch', 'scratch'], ['merge_policy', 'ask'])
    expect(ui.ed().msg.text).toBe('2 unsaved changes · default branch, merge policy')
    ui.m.focusLog.length = 0
    ui.clickForm('cancel-edit')
    expect([ui.editor(), [...ui.m.focusLog], ui.table().rows[2]?.edit.expanded]).toEqual([null, ['Edit acme/cli-tools'], 'false'])
    ui.toggle('acme/cli-tools')
    const re = ui.ed()
    expect([vals(re)['default_branch'], vals(re)['merge_policy'], re.msg.text, re.save.disabled]).toEqual(['release/v2', 'auto', '', true])
    ui.set(['max_retries', '9'])
    ui.m.focusLog.length = 0
    ui.key('Enter')
    expect(ui.editor()).not.toBeNull()
    ui.key('Escape')
    expect([ui.editor(), [...ui.m.focusLog]]).toEqual([null, ['Edit acme/cli-tools']])
    ui.toggle('acme/cli-tools')
    expect(vals(ui.ed())['max_retries']).toBe('2')
    ui.set(['default_branch', 'other'])
    ui.toggle('tozes/factonio')
    expect(ui.ed().slug).toBe('tozes-factonio')
    expect(findAll(ui.tree, hasC('fc-repo-ed')).length).toBe(1)
    expect(ui.table().order.at(-1)).toBe('editor:tozes-factonio')
    ui.toggle('acme/cli-tools')
    expect(vals(ui.ed())['default_branch']).toBe('release/v2')
    ui.toggle('acme/cli-tools')
    expect(ui.editor()).toBeNull()
    expect(ui.rests()).toEqual([])
  })

  test('unsafe max_retries is rejected in the editor: no PATCH, draft kept, rounds focused', async () => {
    for (const n of ['9007199254740992', '9007199254740993', '9'.repeat(309)]) {
      const ui = openOn('tozes/factonio')
      ui.set(['max_retries', n])
      ui.m.focusLog.length = 0
      await ui.submit()
      const f = fieldOf(ui.ed(), 'max_retries')
      expect([ui.rests(), f.value, f.invalid, f.err?.text, [...ui.m.focusLog]]).toEqual([[], n, 'true', RANGE, [f.id]])
    }
    // A numeric unsafe value (e.g. a programmatic draft) is equally rejected.
    const ui = openOn('tozes/factonio')
    ui.set(['max_retries', 9007199254740992])
    await ui.submit()
    const f = fieldOf(ui.ed(), 'max_retries')
    expect([ui.rests(), f.value, f.invalid, f.err?.text]).toEqual([[], 9007199254740992, 'true', RANGE])
  })
})

// --- background refresh --------------------------------------------------------------------------

const saveOk = async (ui: ReposUi) => {
  ui.setRest(() => ({ ok: true }))
  await ui.submit()
  return ui.rests()
}

describe('repository editor background refresh', () => {
  test('untouched fields follow the refresh; only user edits are dirty and PATCHed', async () => {
    const ui = openOn('tozes/factonio')
    ui.set(['default_branch', 'user-feature'])
    expect(ui.ed().msg.text).toBe('1 unsaved change · default branch')
    ui.refresh(withR0(REFRESHED_PROVIDER))
    const after = ui.ed()
    expect(after.msg.text).toBe('1 unsaved change · default branch')
    expect(vals(after)).toEqual({ default_branch: 'user-feature', merge_policy: 'ask', merge_method: '', publish_policy: 'auto', max_retries: '3', design_provider: 'hermes', design_approval: '', default_rigor: '', generated_rebuild_command: '' })
    expect(await saveOk(ui)).toEqual(patch('tozes-factonio', { default_branch: 'user-feature' }))
    expect(ui.editor()).toBeNull()
    // Editing a field, then a refresh changing that same field: the user's edit wins.
    const keep = openOn('tozes/factonio')
    keep.set(['merge_policy', 'ask'])
    keep.refresh(withR0({ merge_policy: 'auto', max_retries: 6 }))
    const k = keep.ed()
    expect([k.msg.text, vals(k)['merge_policy'], vals(k)['max_retries']]).toEqual(['1 unsaved change · merge policy', 'ask', '6'])
    await keep.submitPending()
    expect(keep.rests()).toEqual(patch('tozes-factonio', { merge_policy: 'ask' }))
  })

  test('after a refresh, choosing the original merge policy again is kept and sent', async () => {
    const ui = openOn('tozes/factonio')
    ui.refresh(withR0({ merge_policy: 'ask' }))
    expect([vals(ui.ed())['merge_policy'], ui.ed().save.disabled]).toEqual(['ask', true])
    ui.set(['merge_policy', 'auto'])
    expect([vals(ui.ed())['merge_policy'], ui.ed().msg.text, ui.ed().save.disabled]).toEqual(['auto', '1 unsaved change · merge policy', false])
    expect(await saveOk(ui)).toEqual(patch('tozes-factonio', { merge_policy: 'auto' }))
  })

  test('after a refresh, choosing Inherit for the provider is kept and sent as null', async () => {
    const ui = openOn('tozes/factonio')
    ui.refresh(withR0({ design_provider: 'hermes', effective_design_provider: 'hermes', resolved_design_provider: 'hermes' }))
    expect(vals(ui.ed())['design_provider']).toBe('hermes')
    ui.set(['design_provider', ''])
    expect([vals(ui.ed())['design_provider'], ui.ed().msg.text, ui.ed().save.disabled]).toEqual(['', '1 unsaved change · design provider', false])
    expect(await saveOk(ui)).toEqual(patch('tozes-factonio', { design_provider: null }))
  })

  test('after a refresh, typing the original branch and rounds is kept and sent', async () => {
    const ui = openOn('tozes/factonio')
    ui.refresh(withR0({ default_branch: 'develop', max_retries: 5 }))
    expect([vals(ui.ed())['default_branch'], vals(ui.ed())['max_retries']]).toEqual(['develop', '5'])
    ui.set(['default_branch', 'main'], ['max_retries', '3'])
    const ed = ui.ed()
    expect([vals(ed)['default_branch'], vals(ed)['max_retries'], ed.msg.text, ed.save.disabled]).toEqual(['main', '3', '2 unsaved changes · default branch, max retries', false])
    expect(await saveOk(ui)).toEqual(patch('tozes-factonio', { default_branch: 'main', max_retries: 3 }))
  })

  test('untouched fields follow the refresh, then explicitly chosen originals are sent', async () => {
    const first = openOn('tozes/factonio')
    first.set(['default_branch', 'user-feature'])
    first.refresh(withR0(REFRESHED_PROVIDER))
    const r = first.ed()
    expect([vals(r)['default_branch'], vals(r)['merge_policy'], vals(r)['design_provider'], r.msg.text]).toEqual(['user-feature', 'ask', 'hermes', '1 unsaved change · default branch'])
    expect(await saveOk(first)).toEqual(patch('tozes-factonio', { default_branch: 'user-feature' }))
    const ui = openOn('tozes/factonio')
    ui.set(['default_branch', 'user-feature'])
    ui.refresh(withR0(REFRESHED_PROVIDER))
    ui.set(['merge_policy', 'auto'], ['design_provider', ''])
    const c = ui.ed()
    expect([vals(c)['default_branch'], vals(c)['merge_policy'], vals(c)['design_provider']]).toEqual(['user-feature', 'auto', ''])
    expect(c.msg.text).toBe('3 unsaved changes · default branch, merge policy, design provider')
    expect(await saveOk(ui)).toEqual(patch('tozes-factonio', { default_branch: 'user-feature', merge_policy: 'auto', design_provider: null }))
  })

  test('reverting an edit to the live value drops it and the field follows later refreshes', () => {
    const ui = openOn('tozes/factonio')
    ui.set(['merge_policy', 'ask'])
    ui.set(['merge_policy', 'auto'])
    expect(ui.ed().save.disabled).toBe(true)
    ui.refresh(withR0({ merge_policy: 'ask' }))
    expect([vals(ui.ed())['merge_policy'], ui.ed().save.disabled]).toEqual(['ask', true])
  })
})

// --- merge method --------------------------------------------------------------------------------

const MM_OPTIONS = [['squash', 'squash'], ['merge', 'merge'], ['rebase', 'rebase']]
const MM_SQUASH = 'Squash combines the PR into one commit on the base branch.'
const MM_MERGE = 'Merge keeps every PR commit behind a merge commit.'
const MM_REBASE = 'Rebase replays each PR commit onto the base branch.'
const MM_INVALID = 'The global merge method is invalid; pick a method for this repository.'
const MM_ONE = '1 unsaved change · merge method'
const MM_DEFAULTS: Rec = { ...REPO_DEFAULTS, merge_method: 'squash' }
const mmRepo = (r: Rec, own: string | null, effective: string | null): Rec => ({ ...r, merge_method: own, effective_merge_method: effective })
const MM_REPOS = [mmRepo(R0, null, 'squash'), mmRepo(R1, 'rebase', 'rebase'), mmRepo(R2, null, 'squash')]
const MM_DATA: Rec = { repos: MM_REPOS, defaults: MM_DEFAULTS }
const mmWithR0 = (p: Rec): Rec => ({ repos: MM_REPOS.map((x, i) => (i === 0 ? { ...x, ...p } : x)), defaults: MM_DEFAULTS })
const MM_REBASED: Rec = { merge_method: 'rebase', effective_merge_method: 'rebase' }

function mmCell(tree: unknown, slug: string) {
  const tr = get(tree, n => n.type === 'tr' && n.props['data-slug'] === slug, `row ${slug}`)
  const c = find(tr, n => n.type === 'span' && n.props['data-field'] === 'merge_method')
  return c === null ? null : { cls: c.node.props['className'], src: c.node.props['data-src'], title: c.node.props['title'], text: normText(c.node) }
}

const mmLabels = (ui: ReposUi, slug: string): string[] => rowOf(rowsBySlug(ui.table().rows), slug).gateLabels

function mmState(ui: ReposUi) {
  const ed = ui.ed()
  const f = fieldOf(ed, 'merge_method')
  return { value: f.value, options: f.options, hint: f.hint?.text, label: f.label, msg: ed.msg.text, save: ed.save, alert: ed.alert }
}

describe('repository editor: merge method', () => {
  test('table Method row: override vs inherited, and an older backend without merge method keys', () => {
    const ui = new ReposUi(MM_DATA)
    expect(subsOf(ui.tree)).toEqual(['Global defaults: merge auto · method squash · publish ask · 3 retries · design hermes (ask) · rigor standard'])
    expect(mmLabels(ui, 'tozes-factonio')).toEqual(['Merge', 'Method', 'Publish', 'Retries'])
    const inherited = { cls: 'fc-inh', src: 'inherit', title: 'Merge method · inherited from global default', text: 'squash (inherited)' }
    expect(mmCell(ui.tree, 'tozes-factonio')).toEqual(inherited)
    expect(mmCell(ui.tree, 'acme-cli-tools')).toEqual(inherited)
    expect(mmCell(ui.tree, 'acme-web-dashboard')).toEqual({ cls: 'fc-tag fc-tag--set', src: 'set', title: 'Merge method · repository override', text: 'rebase' })
    // Older payloads without merge method keys: no Method row, no defaults fragment; the editor inherits squash.
    const legacy = openOn('tozes/factonio')
    expect(mmLabels(legacy, 'tozes-factonio')).toEqual(['Merge', 'Publish', 'Retries'])
    expect(mmCell(legacy.tree, 'tozes-factonio')).toBeNull()
    expect(subsOf(legacy.tree)).toEqual(['Global defaults: merge auto · publish ask · 3 retries · design hermes (ask) · rigor standard'])
    const s = mmState(legacy)
    expect([s.value, s.options?.[0], s.hint]).toEqual(['', ['', 'Inherit (squash)'], `${MM_SQUASH} (inherited)`])
  })

  test('select sits beside merge policy and follows a custom global default', () => {
    const ui = openOn('tozes/factonio', MM_DATA)
    const ed = ui.ed()
    expect(ed.rows[0]).toEqual(['fc-ed-row fc-ed-row--5', ['default_branch', 'merge_policy', 'merge_method', 'publish_policy', 'max_retries']])
    expect(ed.fieldOrder.slice(0, 3)).toEqual(['default_branch', 'merge_policy', 'merge_method'])
    const o = mmState(ui)
    expect(o.label).toBe('Merge method')
    expect(o.options).toEqual([['', 'Inherit (squash)'], ...MM_OPTIONS])
    expect([o.value, o.hint, o.msg, o.save.disabled]).toEqual(['', `${MM_SQUASH} (inherited)`, '', true])
    const custom = openOn('tozes/factonio', { repos: MM_REPOS.map(x => ({ ...x, effective_merge_method: x['merge_method'] ?? 'rebase' })), defaults: { ...REPO_DEFAULTS, merge_method: 'rebase' } })
    const c = mmState(custom)
    expect(c.options?.[0]).toEqual(['', 'Inherit (rebase)'])
    expect([c.hint, subsOf(custom.tree)[0], mmCell(custom.tree, 'tozes-factonio')?.text])
      .toEqual([`${MM_REBASE} (inherited)`, 'Global defaults: merge auto · method rebase · publish ask · 3 retries · design hermes (ask) · rigor standard', 'rebase (inherited)'])
  })

  test('setting an override PATCHes it; clearing via Inherit PATCHes "inherit"', async () => {
    const ui = openOn('tozes/factonio', MM_DATA)
    ui.set(['merge_method', 'merge'])
    const s = mmState(ui)
    expect([s.value, s.hint, s.msg, s.save.disabled]).toEqual(['merge', MM_MERGE, MM_ONE, false])
    expect(await saveOk(ui)).toEqual(patch('tozes-factonio', { merge_method: 'merge' }))
    expect(ui.editor()).toBeNull()
    const ov = openOn('acme/web-dashboard', MM_DATA)
    const o = mmState(ov)
    expect([o.value, o.hint, o.save.disabled]).toEqual(['rebase', MM_REBASE, true])
    ov.set(['merge_method', ''])
    const c = mmState(ov)
    expect([c.value, c.hint, c.msg, c.save.disabled]).toEqual(['', `${MM_SQUASH} (inherited)`, MM_ONE, false])
    // Clearing sends "inherit" (never "", which the backend rejects with 422).
    expect(await saveOk(ov)).toEqual(patch('acme-web-dashboard', { merge_method: 'inherit' }))
    expect(ov.editor()).toBeNull()
  })

  test('revert drops the edit; background refresh reconciles untouched, pins edits, and Inherit after a refresh is dirty', async () => {
    const rev = openOn('tozes/factonio', MM_DATA)
    rev.set(['merge_method', 'rebase'], ['merge_method', ''])
    expect([mmState(rev).msg, mmState(rev).save.disabled]).toEqual(['', true])
    rev.refresh(mmWithR0({ merge_method: 'merge', effective_merge_method: 'merge' }))
    expect([mmState(rev).value, mmState(rev).save.disabled]).toEqual(['merge', true])
    // Untouched: follows the refresh and is omitted from the PATCH.
    const un = openOn('tozes/factonio', MM_DATA)
    un.set(['default_branch', 'user-feature'])
    un.refresh(mmWithR0(MM_REBASED))
    expect([mmState(un).value, mmState(un).msg]).toEqual(['rebase', '1 unsaved change · default branch'])
    expect(await saveOk(un)).toEqual(patch('tozes-factonio', { default_branch: 'user-feature' }))
    // Edited: the user's choice stays pinned across the refresh.
    const pin = openOn('tozes/factonio', MM_DATA)
    pin.set(['merge_method', 'merge'])
    pin.refresh(mmWithR0(MM_REBASED))
    expect([mmState(pin).value, mmState(pin).msg]).toEqual(['merge', MM_ONE])
    expect(await saveOk(pin)).toEqual(patch('tozes-factonio', { merge_method: 'merge' }))
    // A refresh adds an override; choosing Inherit afterwards is an edit sent as "inherit".
    const inh = openOn('tozes/factonio', MM_DATA)
    inh.refresh(mmWithR0(MM_REBASED))
    expect([mmState(inh).value, mmState(inh).save.disabled]).toEqual(['rebase', true])
    inh.set(['merge_method', ''])
    const i = mmState(inh)
    expect([i.value, i.msg, i.save.disabled]).toEqual(['', MM_ONE, false])
    expect(await saveOk(inh)).toEqual(patch('tozes-factonio', { merge_method: 'inherit' }))
  })

  test('save errors (422 / 404 / 500 / network) keep the selection open for retry', async () => {
    const errors: [string, Error, string][] = [
      ['422', new Error('422: {"detail":"merge_method must be one of inherit, squash, merge, rebase"}'), 'Couldn’t save (422). merge_method must be one of inherit, squash, merge, rebase Your changes are still here.'],
      ['404', new Error('404: {"detail":"Repository \'tozes-factonio\' is not registered."}'), 'Couldn’t save (404). Repository \'tozes-factonio\' is not registered. Your changes are still here.'],
      ['500', Object.assign(new Error('boom'), { statusCode: 500 }), 'Couldn’t save (500). HTTP 500 Your changes are still here.'],
      ['network', new Error('fetch failed'), NET_ALERT],
    ]
    const body = patch('tozes-factonio', { merge_method: 'rebase' })
    let ui: ReposUi | null = null
    for (const [k, err, alert] of errors) {
      ui = openOn('tozes/factonio', MM_DATA)
      ui.set(['merge_method', 'rebase'])
      env.notifications.length = 0
      ui.setRest(() => Promise.reject(err))
      await ui.submit()
      const e = mmState(ui)
      expect([k, ui.editor() !== null, e.value, e.alert, e.save.label, e.save.disabled]).toEqual([k, true, 'rebase', alert, 'Retry save', false])
      expect([k, [...env.notifications], [...ui.m.client.invalidated], ui.rests()]).toEqual([k, [], [], body])
    }
    const last = must(ui)
    expect(await saveOk(last)).toEqual([...body, ...body])
    expect([last.editor(), [...env.notifications], [...last.m.client.invalidated]])
      .toEqual([null, [{ kind: 'info', message: 'Saved settings for tozes/factonio' }], ['factonio/repos']])
  })

  test('an invalid global default fails closed to unknown until a method is picked', async () => {
    const ui = openOn('tozes/factonio', { repos: MM_REPOS.map(x => ({ ...x, effective_merge_method: x['merge_method'] })), defaults: { ...REPO_DEFAULTS, merge_method: null } })
    const inv = mmState(ui)
    expect(inv.options).toEqual([['', 'Inherit (unknown)'], ...MM_OPTIONS])
    expect(inv.hint).toBe(MM_INVALID)
    expect(subsOf(ui.tree)).toEqual(['Global defaults: merge auto · method unknown · publish ask · 3 retries · design hermes (ask) · rigor standard'])
    expect(mmCell(ui.tree, 'tozes-factonio')).toEqual({ cls: 'fc-inh', src: 'inherit', title: 'Merge method · global default is invalid', text: '— (inherited)' })
    expect(mmCell(ui.tree, 'acme-web-dashboard')?.text).toBe('rebase')
    expect(mmLabels(ui, 'tozes-factonio')).toEqual(['Merge', 'Method', 'Publish', 'Retries'])
    ui.set(['merge_method', 'squash'])
    const p = mmState(ui)
    expect([p.value, p.hint, p.msg]).toEqual(['squash', MM_SQUASH, MM_ONE])
    expect(await saveOk(ui)).toEqual(patch('tozes-factonio', { merge_method: 'squash' }))
  })

  test('a repository effective_merge_method of null fails closed with a valid or omitted global default', async () => {
    // effective_merge_method: null alone must never read as squash.
    for (const [k, defaults] of [['validDefault', MM_DEFAULTS], ['omittedDefault', REPO_DEFAULTS]] as const) {
      const ui = openOn('tozes/factonio', { repos: MM_REPOS.map((x, j) => (j === 0 ? { ...x, merge_method: null, effective_merge_method: null } : x)), defaults })
      const o = mmState(ui)
      expect([k, o.options]).toEqual([k, [['', 'Inherit (unknown)'], ...MM_OPTIONS]])
      expect([k, o.value, o.hint, o.save.disabled]).toEqual([k, '', MM_INVALID, true])
      expect([k, mmCell(ui.tree, 'tozes-factonio')?.text]).toEqual([k, '— (inherited)'])
      ui.set(['merge_method', 'merge'])
      const p = mmState(ui)
      expect([k, p.value, p.hint, p.msg]).toEqual([k, 'merge', MM_MERGE, MM_ONE])
      expect([k, await saveOk(ui)]).toEqual([k, patch('tozes-factonio', { merge_method: 'merge' })])
    }
  })
})

// --- generated rebuild command -------------------------------------------------------------------

describe('repository editor: generated rebuild command', () => {
  test('field, equivalent re-spacing, validation and argv PATCH', async () => {
    const ui = openOn('acme/web-dashboard')
    const f = fieldOf(ui.ed(), 'generated_rebuild_command')
    expect([f.label, f.tag, f.type, f.value]).toEqual(['Generated rebuild command', 'input', 'text', 'bun run build:desktop'])
    expect([f.className, f.placeholder, f.spellCheck, f.autoComplete]).toEqual(['fc-input fc-mono', 'bun run build:desktop', false, 'off'])
    expect(f.describedBy).toBe(must(f.hint).id)
    expect(f.hint?.text).toContain('without a shell')
    expect(f.hint?.text).toContain('empty to clear')
    // Equivalent re-spacing of the live argv is not a change.
    ui.set(['generated_rebuild_command', '  bun  run\tbuild:desktop '])
    expect([ui.ed().msg.text, ui.ed().save.disabled]).toEqual(['', true])
    // Invalid text is dirty, so Save runs validation and blocks the PATCH.
    ui.set(['generated_rebuild_command', 'make "x'])
    expect([ui.ed().msg.text, ui.ed().save.disabled]).toEqual(['1 unsaved change · rebuild command', false])
    ui.m.focusLog.length = 0
    await ui.submit()
    const g = fieldOf(ui.ed(), 'generated_rebuild_command')
    expect(ui.rests()).toEqual([])
    expect([g.invalid, g.err?.text, g.describedBy, g.value]).toEqual(['true', 'Unclosed double quote.', g.err?.id, 'make "x'])
    expect([...ui.m.focusLog]).toEqual([g.id])
    expect(ui.ed().msg.text).toBe('Fix 1 field to save.')
    ui.set(['generated_rebuild_command', "make 'a b'"])
    expect(fieldOf(ui.ed(), 'generated_rebuild_command').invalid).toBeNull()
    expect(await saveOk(ui)).toEqual(patch('acme-web-dashboard', { generated_rebuild_command: ['make', 'a b'] }))
    expect(ui.editor()).toBeNull()
  })

  test('clearing sends null; empty on an unset command is no change', async () => {
    const ui = openOn('acme/web-dashboard')
    ui.set(['generated_rebuild_command', '   '])
    expect(ui.ed().msg.text).toBe('1 unsaved change · rebuild command')
    expect(await saveOk(ui)).toEqual(patch('acme-web-dashboard', { generated_rebuild_command: null }))
    const unset = openOn('acme/cli-tools')
    unset.set(['generated_rebuild_command', ''])
    expect([unset.ed().msg.text, unset.ed().save.disabled]).toEqual(['', true])
  })

  test('refresh reconciles an untouched command; a typed one wins; errors keep it; discard / Escape reset', async () => {
    const live = withR0({ generated_rebuild_command: ['npm', 'run', 'gen'] })
    const rec = openOn('tozes/factonio')
    rec.set(['default_branch', 'user-feature'])
    rec.refresh(live)
    expect([vals(rec.ed())['generated_rebuild_command'], rec.ed().msg.text]).toEqual(['npm run gen', '1 unsaved change · default branch'])
    expect(await saveOk(rec)).toEqual(patch('tozes-factonio', { default_branch: 'user-feature' }))
    const kept = openOn('tozes/factonio')
    kept.set(['generated_rebuild_command', 'make gen'])
    kept.refresh(live)
    expect([vals(kept.ed())['generated_rebuild_command'], kept.ed().msg.text]).toEqual(['make gen', '1 unsaved change · rebuild command'])
    // API failure keeps the typed draft for retry.
    kept.setRest(() => Promise.reject(new Error('fetch failed')))
    await kept.submit()
    expect(kept.rests()).toEqual(patch('tozes-factonio', { generated_rebuild_command: ['make', 'gen'] }))
    expect([kept.ed().alert, vals(kept.ed())['generated_rebuild_command']]).toEqual([NET_ALERT, 'make gen'])
    // Discard edits resets; Escape closes; neither PATCHes.
    const ui = openOn('acme/web-dashboard')
    ui.set(['generated_rebuild_command', 'make "x'])
    await ui.submit()
    ui.clickForm('reset-edit')
    const d = fieldOf(ui.ed(), 'generated_rebuild_command')
    expect([d.value, d.invalid, ui.ed().save.disabled]).toEqual(['bun run build:desktop', null, true])
    ui.set(['generated_rebuild_command', 'make other'])
    ui.key('Escape')
    expect([ui.editor(), ui.rests()]).toEqual([null, []])
    ui.toggle('acme/web-dashboard')
    expect(vals(ui.ed())['generated_rebuild_command']).toBe('bun run build:desktop')
  })
})

// --- publish policy ------------------------------------------------------------------------------

describe('repository editor: publish policy', () => {
  test('two-option select with a one-field partial PATCH', async () => {
    const ui = openOn('tozes/factonio')
    const f = fieldOf(ui.ed(), 'publish_policy')
    expect([f.label, f.tag, f.value]).toEqual(['Publish policy', 'select', 'auto'])
    // No inherit option.
    expect([f.options, f.disabledOptions]).toEqual([[['auto', 'auto'], ['ask', 'ask']], []])
    expect(f.hint?.text).toBe('auto pushes and opens a PR once verified; ask keeps work local until you approve.')
    expect(f.describedBy).toBe(must(f.hint).id)
    expect(f.id).toEndWith('-publish_policy')
    ui.set(['publish_policy', 'ask'])
    expect([ui.ed().msg.text, ui.ed().save.disabled, vals(ui.ed())['publish_policy']]).toEqual(['1 unsaved change · publish policy', false, 'ask'])
    ui.set(['publish_policy', 'auto'])
    expect([ui.ed().msg.text, ui.ed().save.disabled]).toEqual(['', true])
    ui.set(['publish_policy', 'ask'])
    expect(await saveOk(ui)).toEqual(patch('tozes-factonio', { publish_policy: 'ask' }))
    expect(ui.editor()).toBeNull()
    // A valid ask repo: still only the two policy options, no unknown placeholder.
    const ask = fieldOf(openOn('acme/web-dashboard').ed(), 'publish_policy')
    expect([ask.value, ask.options, ask.disabledOptions]).toEqual(['ask', [['auto', 'auto'], ['ask', 'ask']], []])
  })

  test('an explicit null policy is unknown, never auto; choosing auto is an edit', async () => {
    const repos = [{ ...R0, publish_policy: null }, R1, { ...R2, publish_policy: 'bogus' }]
    const ui = new ReposUi({ repos, defaults: { ...REPO_DEFAULTS, publish_policy: null } })
    const unknownSubs = ['Global defaults: merge auto · publish unknown · 3 retries · design hermes (ask) · rigor standard']
    expect(subsOf(ui.tree)).toEqual(unknownSubs)
    const [nullCell, askCell, bogusCell] = ui.table().rows.map(r => r.publish)
    for (const cell of [nullCell, bogusCell]) expect([cell?.text, cell?.pol, cell?.title]).toEqual(['—', null, 'publish policy: unknown'])
    expect([askCell?.text, askCell?.pol]).toEqual(['ask', 'ask'])
    ui.toggle('tozes/factonio')
    const f = fieldOf(ui.ed(), 'publish_policy')
    // A real DOM <select> needs a matching '' option, else it shows the first option (auto).
    expect([f.value, f.options, f.disabledOptions]).toEqual(['', [['', 'unknown — pick one'], ['auto', 'auto'], ['ask', 'ask']], [['', 'unknown — pick one']]])
    expect([ui.ed().msg.text, ui.ed().save.disabled]).toEqual(['', true])
    ui.set(['publish_policy', 'auto'])
    const d = fieldOf(ui.ed(), 'publish_policy')
    expect([d.value, d.options, ui.ed().msg.text, ui.ed().save.disabled]).toEqual(['auto', [['auto', 'auto'], ['ask', 'ask']], '1 unsaved change · publish policy', false])
    await ui.submit()
    expect(ui.rests()).toEqual(patch('tozes-factonio', { publish_policy: 'auto' }))
    expect(subsOf(new ReposUi({ repos: REPOS, defaults: { ...REPO_DEFAULTS, publish_policy: 'bogus' } }).tree)).toEqual(unknownSubs)
    const { publish_policy: _p, ...noPolicyDefaults } = REPO_DEFAULTS
    expect(subsOf(new ReposUi({ repos: REPOS, defaults: noPolicyDefaults }).tree))
      .toEqual(['Global defaults: merge auto · publish auto · 3 retries · design hermes (ask) · rigor standard'])
  })

  test('an older backend without publish_policy falls back to the global default', async () => {
    const legacy = REPOS.map(({ publish_policy: _x, ...r }) => r)
    const ui = new ReposUi({ repos: legacy, defaults: { ...REPO_DEFAULTS, publish_policy: 'auto' } })
    for (const cell of ui.table().rows.map(r => r.publish)) expect([cell.text, cell.pol, cell.title]).toEqual(['auto', 'auto', 'auto: publishes automatically'])
    ui.toggle('tozes/factonio')
    const f = fieldOf(ui.ed(), 'publish_policy')
    expect([f.value, f.options, f.disabledOptions, ui.ed().msg.text, ui.ed().save.disabled]).toEqual(['auto', [['auto', 'auto'], ['ask', 'ask']], [], '', true])
    ui.set(['default_branch', 'trunk'])
    expect(ui.ed().msg.text).toBe('1 unsaved change · default branch')
    await ui.submit()
    expect(ui.rests()).toEqual(patch('tozes-factonio', { default_branch: 'trunk' }))
    expect(new ReposUi({ repos: legacy, defaults: REPO_DEFAULTS }).table().rows.map(r => r.publish.text)).toEqual(['ask', 'ask', 'ask'])
  })
})

// --- default rigor -------------------------------------------------------------------------------

describe('repository editor: default rigor', () => {
  test('Rigor column: inherited vs override badges, older backends inherit standard', () => {
    const ui = new ReposUi(RIGOR_DATA)
    const sub = normText(get(ui.tree, n => n.props['className'] === 'fc-sec-sub' && normText(n).startsWith('Global defaults')))
    expect(sub).toStartWith('Global defaults: merge auto · ')
    expect(sub).toEndWith(' · rigor standard')
    expect(readRigorCells(ui.tree)).toEqual({
      'tozes-factonio': { cls: 'fc-inh', text: 'standard (inherited)', title: 'Inherited from global default', rigor: null, glyph: false },
      'acme-web-dashboard': { cls: 'fc-tag fc-tag--set', text: 'high', title: 'Repository override · multi-vendor panel', rigor: 'high', glyph: true },
      'acme-cli-tools': { cls: 'fc-tag fc-tag--set', text: 'standard', title: 'Repository override', rigor: 'standard', glyph: false },
    })
    const legacy = Object.values(readRigorCells(new ReposUi(DATA).tree)) as Rec[]
    expect(legacy.length).toBe(3)
    for (const cell of legacy) expect([cell['cls'], cell['text']]).toEqual(['fc-inh', 'standard (inherited)'])
  })

  test('Rigor field: options, hints and dirty tracking', () => {
    const ui = openOn('tozes/factonio', RIGOR_DATA)
    const f = fieldOf(ui.ed(), 'default_rigor')
    expect([f.label, f.tag, f.labelFor, f.describedBy, f.value]).toEqual(['Rigor', 'select', f.id, f.hint?.id, ''])
    expect(f.options).toEqual([['', 'Inherit (standard)'], ['standard', 'Standard'], ['high', 'High (multi-vendor panel)']])
    // No redundant (inherited) suffix.
    expect(f.hint?.text).toBe(STD_HINT)
    ui.set(['default_rigor', 'high'])
    const h = fieldOf(ui.ed(), 'default_rigor')
    expect([h.value, h.hint?.text]).toEqual(['high', 'Multi-vendor panel: needs ≥2 verify models from distinct vendor families; fails closed on disagreement.'])
    expect([ui.ed().msg.text, ui.ed().save.disabled]).toEqual(['1 unsaved change · rigor', false])
    // Choosing the live value again drops the edit.
    ui.set(['default_rigor', ''])
    expect([ui.ed().msg.text, ui.ed().save.disabled]).toEqual(['', true])
    ui.set(['default_rigor', 'standard'])
    expect(fieldOf(ui.ed(), 'default_rigor').hint?.text).toBe(STD_HINT)
    const high = openOn('acme/web-dashboard', RIGOR_DATA)
    expect(fieldOf(high.ed(), 'default_rigor').value).toBe('high')
    high.set(['default_rigor', ''])
    expect(fieldOf(high.ed(), 'default_rigor').hint?.text).toBe(STD_HINT)
    const two = openOn('acme/cli-tools', RIGOR_DATA)
    two.set(['merge_policy', 'ask'], ['default_rigor', 'high'])
    expect(two.ed().msg.text).toBe('2 unsaved changes · merge policy, rigor')
  })

  test('Rigor PATCH bodies: override, clear to inherit, combined with another field', async () => {
    const ui = openOn('tozes/factonio', RIGOR_DATA)
    ui.set(['default_rigor', 'high'])
    await ui.submit()
    expect(ui.rests()).toEqual(patch('tozes-factonio', { default_rigor: 'high' }))
    expect(ui.editor()).toBeNull()
    const clear = openOn('acme/web-dashboard', RIGOR_DATA)
    clear.set(['default_rigor', ''])
    await clear.submit()
    expect(clear.rests()).toEqual(patch('acme-web-dashboard', { default_rigor: null }))
    const two = openOn('acme/cli-tools', RIGOR_DATA)
    two.set(['merge_policy', 'ask'], ['default_rigor', 'high'])
    await two.submit()
    expect(two.rests()).toEqual(patch('acme-cli-tools', { merge_policy: 'ask', default_rigor: 'high' }))
  })
})

// --- Decision Trail publish rows -----------------------------------------------------------------

const W2 = 'omnim-ai-factonio-wave-2-watchdog-liveness'
const dec = (o: Rec): Rec => ({ workstream: W2, repo_slug: 'omnim-ai-factonio', supersedes_id: null, superseded_by: [], is_superseded: false, evidence: {}, ...o })
const AUDIT_CLEAN = { ok: true, clean: true, inspected: 8, active_inspected: 7, counts: {}, findings: [], filters: {} }
const PUB = [
  dec({ id: 'dec_9a8c4f10b2', ts: '2026-11-25T17:10:00.000000Z', phase: 'publish', card_id: 't_pub1', actor: 'human', decision: 'publish_change', why: 'Published the verified branch.', evidence: { pr_number: 42, head_sha: '8f2c1a9e77', branch: 'feat/publish-policy', base_branch: 'main', draft: false }, result: 'published', supersedes_id: 'dec_7f2e1d84c1' }),
  dec({ id: 'dec_7f2e1d84c1', ts: '2026-11-25T17:00:00.000000Z', phase: 'publish', card_id: 't_pub1', actor: 'orchestrator', decision: 'publish_change', why: 'Refused: publish_policy is ask.', evidence: { head_sha: '3b9e014c2d', branch: 'feat/publish-policy', base_branch: 'main' }, result: 'refused', superseded_by: ['dec_9a8c4f10b2'], is_superseded: true }),
  dec({ id: 'dec_draftlong01', ts: '2026-11-25T16:55:00.000000Z', phase: 'publish', card_id: 't_pub2', actor: 'orchestrator', decision: 'publish_change', why: 'Draft PR.', evidence: { branch: 'b'.repeat(60), base_branch: 'develop', draft: true }, result: 'published' }),
  dec({ id: 'd_f012c8a47b99', ts: '2026-11-25T16:40:00.000000Z', phase: 'merge', card_id: 't_bcf5502a', actor: 'orchestrator', decision: 'pr_merged', why: 'Squash-merged PR #12 after GraphQL readback confirmed all four gate tiers green.', evidence: { pr_number: 12, head_sha: '5d178304', tests_passed: 114 }, result: 'merged' }),
]
const TRAIL_REPOS = [{ ...R0, slug: 'omnim-ai-factonio', repo: 'omnim-ai/factonio', url: 'https://github.com/omnim-ai/factonio' }, { ...R1, slug: 'acme-api', repo: 'acme/api', url: 'https://github.com/acme/api' }]

const trailSec = (tree: unknown): HostNode => get(tree, n => n.type === 'section' && n.props['aria-labelledby'] === 'fc-trail-h', 'trail section')

function rowTitle(main: HostNode): string {
  const h3 = get(main, n => n.type === 'h3', 'row title')
  const children: unknown[] = [h3.props['children']].flat(Infinity)
  return normText(children.filter(c => !(isNode(c) && hasC('fc-dh-actor')(c))))
}

function readDhRow(r: HostNode) {
  const main = get(r, hasC('fc-dh-main'), 'row main')
  const res = get(main, hasC('fc-dh-result'), 'row result')
  const chain = find(r, hasC('fc-dh-chain'))
  return {
    id: r.props['data-id'], human: pv(r, 'data-human'), phase: normText(get(main, hasC('fc-dh-phase'))),
    title: rowTitle(main), result: normText(res), tone: pv(res, 'data-tone'),
    pills: findAll(main, n => hasC('fc-chip')(n) && n.props['data-ev'] !== undefined).map(p => ({ ev: p.node.props['data-ev'], text: normText(p.node), title: pv(p.node, 'title') })),
    chain: chain === null ? null : findAll(chain.node, hasC('fc-dh-chain-item')).map(i => pv(i.node, 'data-id')),
  }
}

function phaseSelect(tree: unknown): HostNode {
  return get(trailSec(tree), n => n.type === 'select' && n.props['data-filter'] === 'phase', 'phase filter')
}

const phaseGroups = (sel: HostNode) => findAll(sel, n => n.type === 'optgroup').map(g => [g.node.props['label'], findAll(g.node, n => n.type === 'option').map(o => [o.node.props['value'], normText(o.node), !!o.node.props['disabled']])])
const trailRows = (tree: unknown) => findAll(trailSec(tree), hasC('fc-dh-row')).map(h => readDhRow(h.node))

describe('Decision Trail publish rows', () => {
  test('publish phase tone, the branch → base pill and the publish-only filter', () => {
    const trail = { decisions: PUB, summary: { total: PUB.length, active: PUB.length - 1, superseded: 1, by_workstream: { [W2]: PUB.length } }, filters: {} }
    env.queryData = {
      trail: opts => ({ data: opts.queryKey[2] === 'audit' ? AUDIT_CLEAN : trail, isLoading: false, isError: false }),
    }
    const ui = new ReposUi({ repos: TRAIL_REPOS, defaults: REPO_DEFAULTS }, 'decisions')
    expect(phaseGroups(phaseSelect(ui.tree))[0]?.[1]).toContainEqual(['publish', 'publish (3)', false])
    const rows = Object.fromEntries(trailRows(ui.tree).map(r => [String(r.id), r]))
    // The refused attempt nests under its correction.
    expect(rows['dec_7f2e1d84c1']).toBeUndefined()
    const pub = must(rows['dec_9a8c4f10b2'])
    expect([pub.phase, pub.result, pub.tone, pub.title, pub.human]).toEqual(['publish', 'published', 'ok', 'Publish change', 'true'])
    // Fixed scan order: PR, branch → base, sha; base_branch folds into the branch pill.
    expect(pub.pills).toEqual([
      { ev: 'pr_number', text: 'PR #42', title: 'Open omnim-ai/factonio#42' },
      { ev: 'branch', text: 'branch feat/publish-policy → main', title: 'branch feat/publish-policy → base main' },
      { ev: 'head_sha', text: '8f2c1a9', title: 'head_sha 8f2c1a9e77' },
      { ev: 'more', text: '+1 more', title: null },
    ])
    expect(pub.chain).toEqual([])
    const long = must(rows['dec_draftlong01'])
    expect([long.pills[0]?.text, long.pills[0]?.title]).toEqual([`branch ${'b'.repeat(48)} → develop`, `branch ${'b'.repeat(60)} → base develop`])
    expect([long.pills[1]?.ev, long.pills[1]?.text]).toEqual(['draft', 'draft'])
    const onChange = phaseSelect(ui.tree).props['onChange'] as (e: { target: { value: string } }) => void
    onChange({ target: { value: 'publish' } })
    ui.render()
    expect(trailRows(ui.tree).map(r => r.phase)).toEqual(['publish', 'publish'])
    expect(phaseSelect(ui.tree).props['value']).toBe('publish')
  })
})

describe('repository forge', () => {
  const GL = { ...R1, slug: 'grp-sub-app', repo: 'grp/sub/app', forge: 'gitlab', host: 'gitlab.internal:8443', url: 'https://gitlab.internal:8443/grp/sub/app' }
  const LOCAL = { ...R2, slug: 'local-tool', repo: 'local/tool', forge: 'local', host: null, url: null }
  const BROKEN = { ...R0, slug: 'broken', repo: 'acme/broken', forge: null }
  const forgeCell = (tree: unknown, slug: string) => {
    const tr = must(find(tree, n => n.type === 'tr' && n.props['data-slug'] === slug), slug).node
    const cell = must(find(tr, n => n.props['data-field'] === 'forge'), `${slug} forge`).node
    expect(cell.props['title']).toBe(normText(cell))
    return [cell.props['data-forge'], normText(cell)]
  }

  test('each row names its forge, a self-hosted host:port and nested GitLab path; an invalid forge is never guessed', () => {
    const ui = new ReposUi({ repos: [R0, GL, LOCAL, BROKEN], defaults: REPO_DEFAULTS })
    expect(['tozes-factonio', 'grp-sub-app', 'local-tool', 'broken'].map(s => forgeCell(ui.tree, s))).toEqual([
      ['github', 'GitHub'], ['gitlab', 'GitLab · gitlab.internal:8443'], ['local', 'Local'], ['unknown', 'Unknown forge']
    ])
    expect(normText(must(find(ui.tree, n => n.type === 'tr' && n.props['data-slug'] === 'grp-sub-app')).node)).toContain('grp/sub/app')
  })

  test('the editor header repeats the forge', () => {
    const ui = openOn('grp/sub/app', { repos: [R0, GL], defaults: REPO_DEFAULTS })
    expect(normText(must(find(ui.tree, n => n.props['data-field'] === 'panel-forge'), 'panel forge').node)).toBe('GitLab · gitlab.internal:8443')
  })
})
