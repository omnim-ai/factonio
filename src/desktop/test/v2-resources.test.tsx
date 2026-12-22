// Shared resources on /v2: the owner's Settings section (GET /v2/policy `resources`, PUT /v2/resources with the
// server's removal preview, which drains; no client inference of busy or retiring slots) and the Resources tab
// (GET /v2/resources). No JSX: this module loads before the harness mocks it.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult, RestHandler } from './harness'
import { byAttr, env, find, findAll, fire, get, hasCls, makeEvent, mountArea, must, normText, setLocation, tick } from './harness'
import type { PolicyResponse, ResourcesConfirmV2 } from '../types/api.generated'
import { POLICY, REPOS } from './policy-fixtures'

const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }

function answer(over: Readonly<Record<string, QueryResult>> = {}): void {
  const table: Record<string, QueryResult> = { status: ok({ capabilities: ['v2_repos', 'v2_policy'], attention: null }), repos: ok(REPOS), policy: ok(POLICY), ...over }
  env.queryData = { v2: (o: UseQueryOptions<unknown>) => table[String(o.queryKey[2])] ?? LOADING }
}

function mountRepos(query = '', rest?: RestHandler): Mounted & { tree: () => unknown } {
  const m = mountArea('page', rest === undefined ? {} : { rest })
  setLocation(`#/factonio?tab=settings${query}`)
  const render = () => { m.render(); return m.render() }
  return { ...m, render, tree: render }
}

beforeEach(() => {
  env.navigations.length = 0
  env.notifications.length = 0
})
afterEach(() => { env.queryData = {} })

const click = (tree: unknown, node: HostNode) => fire(must(find(tree, n => n === node)))
const restLog = (m: Mounted) => m.rests.map(r => ({ path: r.path, method: r.opts?.method ?? 'GET', body: r.opts?.body ?? null }))

// --- shared resources (GET /v2/policy resources, PUT /v2/resources, the Resources tab) ------------------------

const NAME_HINT = 'Up to 64 letters, digits and _, starting with a letter. Names may not differ only by case.'
const SLOT_HINT = 'Slot names are unique: up to 64 letters, digits, dots, underscores, colons or hyphens.'
const RESOURCES: PolicyResponse['resources'] = { tab: false, name_hint: NAME_HINT, slot_hint: SLOT_HINT, max_slots: 4096, error: null, items: [
  { name: 'browser', slots: ['0'], in_use: 1, queued: 2, busy: ['0'], retiring: [], configured: true },
  { name: 'port', slots: ['10001', '10002'], in_use: 0, queued: 0, busy: [], retiring: [], configured: true },
  { name: 'display', slots: [':1', ':2'], in_use: 0, queued: 0, busy: [], retiring: [], configured: true },
] }

function openResources(rest?: RestHandler, resources: PolicyResponse['resources'] = RESOURCES) {
  answer({ policy: ok({ ...POLICY, resources }) })
  return mountRepos('&section=policy', rest)
}
const resSection = (tree: unknown) => get(tree, byAttr('data-section', 'fc2-pr-h'))
const resForm = (tree: unknown) => get(tree, byAttr('data-resources-editor', 'true'), 'resources form')
const resInput = (tree: unknown, name: string) => get(resForm(tree), n => n.type === 'input' && n.props['name'] === name, name)
const chips = (tree: unknown) => findAll(get(resForm(tree), hasCls('fc2-res-chips')), n => hasCls('fc2-chip')(n) || hasCls('fc2-res-gap')(n)).map(h => normText(h.node))
const named = (tree: unknown) => findAll(resForm(tree), n => n.type === 'input' && String(n.props['name']).startsWith('slot-')).map(h => h.node.props['value'])
const pressedNaming = (tree: unknown) => get(resForm(tree), n => n.props['data-value'] !== undefined && n.props['aria-pressed'] === 'true').props['data-value']
const saveBtn = (tree: unknown) => get(resForm(tree), byAttr('data-action', 'save-resources'))
const barHint = (tree: unknown) => normText(get(get(resForm(tree), hasCls('fc2-res-formbar')), hasCls('fc2-res-grow')))
function type(tree: unknown, name: string, value: string): void {
  (resInput(tree, name).props['onChange'] as (e: { target: { value: string } }) => void)({ target: { value } })
}
function press(m: { render: () => unknown }, action: string): unknown {
  const tree = m.render()
  click(tree, get(tree, byAttr('data-action', action), action))
  return m.render()
}
function edit(m: { render: () => unknown }, name: string): unknown {
  const tree = m.render()
  click(tree, get(tree, byAttr('aria-label', `Edit ${name}`)))
  return m.render()
}
function naming(m: { render: () => unknown }, value: string): unknown {
  const tree = m.render()
  click(tree, get(resForm(tree), n => n.props['data-value'] === value, value))
  return m.render()
}
async function settle(m: { render: () => unknown }): Promise<unknown> {
  await tick()
  await tick()
  return m.render()
}
async function saveResources(m: { render: () => unknown }): Promise<unknown> {
  ;(resForm(m.render()).props['onSubmit'] as (e: unknown) => void)(makeEvent())
  return settle(m)
}
const saved = { ok: true, resources: RESOURCES, confirm: null }
/** The list a preview was made over; the confirmed write must send it back. */
const REV = 'a'.repeat(64)
const NO_BUSY: ResourcesConfirmV2 = { affected: [], revision: REV }
/** The server: a `confirmed: false` preview answers `confirm` (no busy slots by default) over its unchanged list
 * (`listed`), a write answers `written`. */
const server = (confirm: ResourcesConfirmV2 = NO_BUSY, written: unknown = saved, listed = RESOURCES): RestHandler => (_path, opts) =>
  (opts?.body as { confirmed?: boolean } | undefined)?.confirmed === false ? { ok: false, resources: listed, confirm } : written
/** Only the writes (`confirmed: true`) of a REST log, previews dropped. */
const writes = (m: Mounted) => restLog(m).filter(r => (r.body as { confirmed?: boolean } | null)?.confirmed !== false)

describe('Shared resources (owner capacity)', () => {
  test('lists each resource with its slot names and live use under one line of help; no form until Add or Edit', () => {
    const tree = openResources().tree()
    expect(findAll(resSection(tree), hasCls('fc2-res-row')).map(h => normText(h.node))).toEqual([
      'browser 0 1 of 1 in use · 2 waiting Edit', 'port 10001 10002 0 of 2 in use Edit', 'display :1 :2 0 of 2 in use Edit',
    ])
    expect(normText(get(resSection(tree), hasCls('fc2-help')))).toBe('Hooks that claim a resource take turns for its slots across every Workstream on this host. Only the host owner can change them.')
    expect(find(tree, byAttr('data-resources-editor', 'true'))).toBeNull()
  })

  test('no resources, an invalid setting, and an older backend without resources', () => {
    expect(normText(resSection(openResources(undefined, { ...RESOURCES, items: [] }).tree()))).toContain('No shared resources are configured.')
    const broken = resSection(openResources(undefined, { ...RESOURCES, items: [], error: 'settings.resources.browser must be a positive integer' }).tree())
    expect(normText(get(broken, hasCls('fc2-note')))).toBe('settings.resources.browser must be a positive integer')
    expect(normText(broken)).not.toContain('No shared resources are configured')  // an error is never empty capacity
    const { resources: _r, ...older } = POLICY
    answer({ policy: ok(older) })
    expect(find(mountRepos('&section=policy').tree(), byAttr('data-section', 'fc2-pr-h'))).toBeNull()
  })

  test('Create numbers slots from a start number, says what is missing, and PUTs the whole set with the new resource', async () => {
    const m = openResources(server())
    let tree = press(m, 'add-resource')
    expect(normText(get(resForm(tree), n => n.type === 'h4'))).toBe('New resource')
    expect(normText(get(resForm(tree), byAttr('id', 'fc2-res-name-hint')))).toBe(NAME_HINT)
    expect([pressedNaming(tree), chips(tree), saveBtn(tree).props['disabled'], barHint(tree)]).toEqual(['numbered', ['0'], true, 'Name the resource to continue.'])
    expect(find(resForm(tree), n => n.type === 'code' && normText(n) === 'FACTONIO_RESOURCE_DB')).toBeNull()
    type(tree, 'name', 'db')
    press(m, 'more-slots')
    tree = press(m, 'more-slots')
    expect(chips(tree)).toEqual(['0', '1', '2'])
    type(tree, 'start', '')
    tree = m.render()
    expect([chips(tree), saveBtn(tree).props['disabled'], barHint(tree)]).toEqual([['—', '—', '—'], true, 'Numbering starts from a whole number.'])
    type(tree, 'start', '10001')
    tree = m.render()
    expect([chips(tree), barHint(tree)]).toEqual([['10001', '10002', '10003'], ''])
    expect(normText(findAll(resForm(tree), hasCls('fc2-help')).map(h => h.node).find(n => normText(n).startsWith('Each hook')))).toBe('Each hook that claims db gets FACTONIO_RESOURCE_DB set to the slot it holds, for example 10001 .')
    tree = await saveResources(m)
    const body = { resources: { browser: ['0'], port: ['10001', '10002'], display: [':1', ':2'], db: ['10001', '10002', '10003'] } }
    expect(restLog(m)).toEqual([{ path: '/v2/resources', method: 'PUT', body: { ...body, confirmed: false } }, { path: '/v2/resources', method: 'PUT', body: { ...body, revision: REV, confirmed: true } }])
    expect(m.client.invalidated).toEqual(['factonio/v2/policy', 'factonio/v2/resources'])
    expect(env.notifications).toEqual([{ kind: 'success', message: 'Saved db' }])
    expect(find(tree, byAttr('data-resources-editor', 'true'))).toBeNull()
  })

  test('Edit shows live use and reopens numbered or named; Save PUTs the set, and Remove asks first', async () => {
    const m = openResources(server())
    let tree = edit(m, 'browser')
    expect([pressedNaming(tree), normText(get(resForm(tree), n => n.type === 'h4'))]).toEqual(['numbered', 'Edit browser · 1 of 1 in use · 2 waiting'])
    expect(pressedNaming(edit(m, 'display'))).toBe('named')
    tree = edit(m, 'port')
    expect([pressedNaming(tree), resInput(tree, 'start').props['value'], chips(tree), normText(saveBtn(tree))]).toEqual(['numbered', '10001', ['10001', '10002'], 'Save'])
    tree = press(m, 'fewer-slots')
    expect(get(resForm(tree), byAttr('data-action', 'fewer-slots')).props['disabled']).toBe(true)
    await saveResources(m)
    edit(m, 'browser')
    tree = press(m, 'remove-resource')
    expect(normText(get(resForm(tree), byAttr('aria-label', 'Confirm removal')))).toBe('Remove browser? Hooks that claim it will wait until it is added back. Keep Remove')
    tree = press(m, 'keep-resource')
    expect(find(resForm(tree), byAttr('aria-label', 'Confirm removal'))).toBeNull()
    press(m, 'remove-resource')
    press(m, 'confirm-remove')
    await settle(m)
    expect(writes(m).map(r => r.body)).toEqual([
      { resources: { browser: ['0'], display: [':1', ':2'], port: ['10001'] }, revision: REV, confirmed: true },
      { resources: { port: ['10001', '10002'], display: [':1', ':2'] }, revision: REV, confirmed: true },
    ])
    expect(env.notifications).toEqual([{ kind: 'success', message: 'Saved port' }, { kind: 'success', message: 'Removed browser' }])
  })

  test('named slots start blank with their numbers shown in them; a blank saves as its number, and typed names survive a smaller count', async () => {
    const m = openResources(server())
    const holders = (tree: unknown) => findAll(resForm(tree), n => n.type === 'input' && String(n.props['name']).startsWith('slot-')).map(h => h.node.props['placeholder'])
    let tree = press(m, 'add-resource')
    type(tree, 'name', 'gpu')
    press(m, 'more-slots')
    press(m, 'more-slots')
    type(m.render(), 'start', '10001')
    tree = naming(m, 'named')
    expect([named(tree), holders(tree), saveBtn(tree).props['disabled']]).toEqual([['', '', ''], ['10001', '10002', '10003'], false])
    expect(normText(findAll(resForm(tree), hasCls('fc2-help')).map(h => h.node).find(n => normText(n).startsWith('A blank slot')))).toBe(`A blank slot takes the number shown in it. ${SLOT_HINT}`)
    tree = press(m, 'more-slots')
    expect(holders(tree)).toEqual(['10001', '10002', '10003', '10004'])
    type(tree, 'slot-0', '9007199254740993')
    type(m.render(), 'slot-2', 'keep')
    tree = m.render()
    expect(holders(tree)).toEqual(['9007199254740993', '9007199254740994', '9007199254740995', '9007199254740996'])
    press(m, 'fewer-slots')
    press(m, 'fewer-slots')
    tree = press(m, 'more-slots')
    expect(named(tree)).toEqual(['9007199254740993', '', 'keep'])
    type(tree, 'slot-0', 'a')
    tree = await saveResources(m)
    expect(writes(m).map(r => r.body)).toEqual([{ resources: { browser: ['0'], port: ['10001', '10002'], display: [':1', ':2'], gpu: ['a', '10002', 'keep'] }, revision: REV, confirmed: true }])
  })

  test('a taken name errors under Name and clears on the next edit; a server reason shows at the foot of the form', async () => {
    const m = openResources(() => Promise.reject({ status: 422, body: { detail: { code: 'invalid_request', message: "settings.resources: resource name must match [a-z][a-z0-9_]*; got 'IP Port'" } } }))
    let tree = press(m, 'add-resource')
    type(tree, 'name', 'browser')
    tree = await saveResources(m)
    expect(restLog(m)).toEqual([])
    expect([normText(get(resForm(tree), byAttr('id', 'fc2-res-name-err'))), resInput(tree, 'name').props['aria-invalid']]).toEqual(['Another resource is named browser.', 'true'])
    type(tree, 'name', 'IP Port')
    tree = m.render()
    expect([find(resForm(tree), byAttr('id', 'fc2-res-name-err')), resInput(tree, 'name').props['aria-invalid']]).toEqual([null, undefined])
    tree = await saveResources(m)
    const alerts = findAll(resForm(tree), byAttr('role', 'alert')).map(h => normText(h.node))
    expect(alerts).toEqual(["settings.resources: resource name must match [a-z][a-z0-9_]*; got 'IP Port'"])
    expect([resInput(tree, 'name').props['value'], env.notifications]).toEqual(['IP Port', []])
  })

  test('a save the server finds removing slots in use confirms they drain, and only the server decides which', async () => {
    const busy = { ...RESOURCES, items: [{ name: 'port', slots: ['10001', '10002', '10003'], in_use: 2, queued: 0, busy: ['10001', '10003'], retiring: [], configured: true }] }
    const confirm: ResourcesConfirmV2 = { affected: [{ name: 'port', labels: ['10003'] }], revision: REV }
    const m = openResources(server(confirm, { ok: true, resources: busy, confirm: null }, busy), busy)
    edit(m, 'port')
    let tree = press(m, 'fewer-slots')
    expect(find(resForm(tree), byAttr('data-removed-busy', 'port 10003'))).toBeNull()  // nothing inferred client-side
    tree = await saveResources(m)
    expect(restLog(m).map(r => r.body)).toEqual([{ resources: { port: ['10001', '10002'] }, confirmed: false }])
    expect(normText(get(resForm(tree), byAttr('data-removed-busy', 'port 10003')))).toBe('Slots in use: port 10003. Busy slots finish their hooks before they are removed, and count toward the limit until then. Back Save; they finish first')
    expect(find(resForm(tree), byAttr('data-action', 'busy-stop'))).toBeNull()  // no Stop now: removal always drains
    tree = press(m, 'busy-finish')
    await settle(m)
    expect(writes(m).map(r => r.body)).toEqual([{ resources: { port: ['10001', '10002'] }, revision: REV, confirmed: true }])
    expect(env.notifications).toEqual([{ kind: 'success', message: 'Saved port' }])
    tree = openResources(undefined, { ...busy, items: [{ name: 'port', slots: ['10001'], in_use: 2, queued: 0, busy: ['10001', '10003'], retiring: ['10003'], configured: true }] }).tree()
    expect(normText(get(resSection(tree), byAttr('data-resource', 'port')))).toContain('2 of 1 in use · 1 removed slot finishing')
  })

  test('removing a busy resource lists its slots that drain; Back keeps the form', async () => {
    const confirm: ResourcesConfirmV2 = { affected: [{ name: 'browser', labels: ['0'] }], revision: REV }
    const m = openResources(server(confirm))
    edit(m, 'browser')
    press(m, 'remove-resource')
    press(m, 'confirm-remove')
    let tree = await settle(m)
    expect(normText(get(resForm(tree), byAttr('data-removed-busy', 'browser 0')))).toBe('Slots in use: browser 0. Busy slots finish their hooks before they are removed, and count toward the limit until then. Back Save; they finish first')
    tree = press(m, 'busy-back')
    expect([find(resForm(tree), byAttr('data-removed-busy', 'browser 0')), writes(m)]).toEqual([null, []])
    press(m, 'remove-resource')
    press(m, 'confirm-remove')
    await settle(m)
    press(m, 'busy-finish')
    await settle(m)
    expect(writes(m).map(r => r.body)).toEqual([{ resources: { port: ['10001', '10002'], display: [':1', ':2'] }, revision: REV, confirmed: true }])
    edit(m, 'port')
    expect(normText(get(resForm(press(m, 'remove-resource')), byAttr('aria-label', 'Confirm removal')))).toBe('Remove port? Hooks that claim it will wait until it is added back. Keep Remove')
  })

  test('an open draft survives a refresh that drops its resource or serves only an error, and Add stays reachable', async () => {
    const m = openResources(server())
    const refresh = (resources: PolicyResponse['resources']) => { answer({ policy: ok({ ...POLICY, resources }) }); m.render(); return m.render() }
    const stale = (t: unknown) => normText(get(resForm(t), byAttr('data-draft-stale', 'true')))
    let tree = edit(m, 'port')
    type(tree, 'name', 'ports')
    tree = refresh({ ...RESOURCES, items: RESOURCES.items.filter(r => r.name !== 'port') })
    expect([resInput(tree, 'name').props['value'], stale(tree), saveBtn(tree).props['disabled']]).toEqual(['ports', 'port is no longer configured; saving adds ports, not port.', false])
    expect(find(tree, byAttr('data-action', 'add-resource'))).not.toBeNull()
    tree = refresh({ ...RESOURCES, items: [], error: 'Live slot use is unavailable: resources.db is unreadable: DatabaseError' })
    expect([resInput(tree, 'name').props['value'], stale(tree)]).toEqual(['ports', "The resource list couldn't be read; your draft is kept."])
    expect([saveBtn(tree).props['disabled'], barHint(tree)]).toEqual([true, 'Saving is off until the resource list loads: a save replaces the whole list.'])
    expect(find(tree, byAttr('data-action', 'add-resource'))).not.toBeNull()
    type(tree, 'name', 'ports2')  // still editable
    await saveResources(m)
    expect(m.rests).toEqual([])  // never a stale replacement of the whole list
    tree = refresh(RESOURCES)
    expect([resInput(tree, 'name').props['value'], saveBtn(tree).props['disabled'], find(resForm(tree), byAttr('data-draft-stale', 'true'))]).toEqual(['ports2', false, null])
  })

  test('a reading carrying its own error keeps the last good list, stale, under that error; saves stay off until it recovers', async () => {
    const STORE = 'Live slot use is unavailable: resources.db is unreadable: DatabaseError'
    const m = openResources(server(), { ...RESOURCES, items: [], error: STORE })
    const refresh = (resources: PolicyResponse['resources']) => { answer({ policy: ok({ ...POLICY, resources }) }); m.render(); return m.render() }
    const rows = (t: unknown) => findAll(resSection(t), hasCls('fc2-res-row')).map(h => normText(h.node))
    const note = (t: unknown) => normText(must(find(resSection(t), byAttr('data-reading-error', 'true'))).node)
    const body = (t: unknown) => get(resSection(t), hasCls('fc2-res-body')).props['data-stale']
    let tree = m.tree()  // a first reading in error: the error alone, never "none configured" nor a stale list
    expect([rows(tree), note(tree), body(tree)]).toEqual([[], STORE, 'false'])
    expect(normText(resSection(tree))).not.toContain('No shared resources are configured')
    tree = refresh(RESOURCES)
    expect([rows(tree)[0], find(resSection(tree), byAttr('data-reading-error', 'true')), body(tree)]).toEqual(['browser 0 1 of 1 in use · 2 waiting Edit', null, 'false'])
    tree = refresh({ ...RESOURCES, items: [], error: STORE })  // the last good usage and queue stay, marked stale
    expect([rows(tree)[0], note(tree), body(tree)]).toEqual(['browser 0 1 of 1 in use · 2 waiting Edit', `${STORE} Showing the last good reading; retrying.`, 'true'])
    expect(normText(resSection(tree))).not.toContain('No shared resources are configured')
    tree = edit(m, 'port')  // a draft opens from the retained row, but never saves over a list it cannot read
    type(tree, 'name', 'ports')
    expect([saveBtn(tree).props['disabled'], barHint(tree)]).toEqual([true, 'Saving is off until the resource list loads: a save replaces the whole list.'])
    await saveResources(m)
    expect(m.rests).toEqual([])  // no automatic or stale write
    tree = refresh({ ...RESOURCES, items: RESOURCES.items.filter(r => r.name === 'port') })  // recovery replaces the retained list; the draft stays
    expect([rows(tree).length, body(tree), find(resSection(tree), byAttr('data-reading-error', 'true')), resInput(tree, 'name').props['value'], saveBtn(tree).props['disabled']]).toEqual([1, 'false', null, 'ports', false])  // port's draft row alone
    expect(find(resSection(tree), byAttr('data-resource', 'browser'))).toBeNull()
  })

  test('a long numbered run collapses to its first slots and the last, in the rows and the form; named slots never do', () => {
    const many = Array.from({ length: 40 }, (_, i) => String(10001 + i))
    const names = Array.from({ length: 8 }, (_, i) => `:${i + 1}`)
    const m = openResources(undefined, { ...RESOURCES, items: [{ name: 'port', slots: many, in_use: 0, queued: 0, busy: [], retiring: [], configured: true }, { name: 'display', slots: names, in_use: 0, queued: 0, busy: [], retiring: [], configured: true }] })
    const rowChips = (name: string) => findAll(get(m.render(), byAttr('data-resource', name)), n => hasCls('fc2-chip')(n) || hasCls('fc2-res-gap')(n)).map(h => normText(h.node))
    expect(rowChips('port')).toEqual(['10001', '10002', '10003', '… 36 more …', '10040'])
    expect(rowChips('display')).toEqual(names)
    expect(chips(edit(m, 'port'))).toEqual(['10001', '10002', '10003', '… 36 more …', '10040'])
    press(m, 'fewer-slots')
    expect(chips(m.render()).length).toBe(5)
    for (let i = 0; i < 33; i++) press(m, 'fewer-slots')
    expect(chips(m.render())).toEqual(['10001', '10002', '10003', '10004', '10005', '10006'])
  })

  test('a removed resource still draining is shown but never editable or resubmitted with another edit', async () => {
    const draining = { ...RESOURCES, items: [RESOURCES.items[0]!, { name: 'port', slots: [], in_use: 1, queued: 0, busy: ['4107'], retiring: ['4107'], configured: false }] }
    const m = openResources(server(NO_BUSY, { ...saved, resources: draining }, draining), draining)
    let tree = m.render()
    const port = get(resSection(tree), byAttr('data-resource', 'port'))
    expect([normText(port), find(port, byAttr('aria-label', 'Edit port'))]).toEqual(['port 4107 Removed · 1 removed slot finishing', null])
    tree = edit(m, 'browser')
    press(m, 'more-slots')
    await saveResources(m)
    tree = press(m, 'add-resource')
    type(tree, 'name', 'gpu')
    await saveResources(m)
    expect(writes(m).map(r => r.body)).toEqual([
      { resources: { browser: ['0', '1'] }, revision: REV, confirmed: true },
      { resources: { browser: ['0'], gpu: ['0'] }, revision: REV, confirmed: true },
    ])
  })

  test('editing one resource resubmits every other resource and slot label exactly as served', async () => {
    const longest = 'a'.repeat(64)
    const exact = { ...RESOURCES, items: [RESOURCES.items[0]!, { name: 'Port_9', slots: [longest, 'x.y_z:9-1', '0'], in_use: 0, queued: 0, busy: [], retiring: [], configured: true }] }
    const m = openResources(server(NO_BUSY, { ...saved, resources: exact }, exact), exact)
    edit(m, 'browser')
    press(m, 'more-slots')
    await saveResources(m)
    expect(writes(m).map(r => r.body)).toEqual([{ resources: { Port_9: [longest, 'x.y_z:9-1', '0'], browser: ['0', '1'] }, revision: REV, confirmed: true }])
  })

  test('Cancel and Escape drop a draft whose preview is still pending, and its answer then saves and shows nothing', async () => {
    for (const how of ['cancel', 'escape']) {
      let release: (v: unknown) => void = () => undefined
      const late = new Promise(resolve => { release = resolve })
      const m = openResources((_p, opts) => (opts?.body as { confirmed?: boolean } | undefined)?.confirmed === false ? late : saved)
      edit(m, 'browser')
      ;(resForm(m.render()).props['onSubmit'] as (e: unknown) => void)(makeEvent())
      const tree = m.render()
      expect(get(resForm(tree), byAttr('data-action', 'cancel-resources')).props['disabled']).toBeUndefined()
      if (how === 'cancel') press(m, 'cancel-resources')
      else (resForm(tree).props['onKeyDown'] as (e: unknown) => void)(makeEvent('Escape'))
      expect(find(m.render(), byAttr('data-resources-editor', 'true'))).toBeNull()
      release({ ok: false, resources: RESOURCES, confirm: NO_BUSY })
      const after = await settle(m)
      expect([writes(m), find(after, byAttr('data-resources-editor', 'true')), env.notifications]).toEqual([[], null, []])
    }
  })

  test('a late save never replaces or closes a newer draft, and edits wait while a save is in flight', async () => {
    let release: (v: unknown) => void = () => undefined
    const late = new Promise(resolve => { release = resolve })
    const m = openResources((_p, opts) => (opts?.body as { confirmed?: boolean } | undefined)?.confirmed === false ? late : saved)
    edit(m, 'browser')
    ;(resForm(m.render()).props['onSubmit'] as (e: unknown) => void)(makeEvent())
    let tree = m.render()
    const disabled = (t: unknown) => [get(t, byAttr('aria-label', 'Edit port')).props['disabled'], get(resForm(t), n => n.type === 'fieldset').props['disabled']]
    expect(disabled(tree)).toEqual([true, true])
    ;(resForm(tree).props['onSubmit'] as (e: unknown) => void)(makeEvent())  // a second submit sends nothing
    expect(restLog(m).length).toBe(1)
    expect(get(resForm(m.render()), byAttr('data-action', 'cancel-resources')).props['disabled']).toBeUndefined()
    press(m, 'cancel-resources')  // Cancel stays available: it drops the draft this save belonged to
    tree = edit(m, 'port')
    type(tree, 'name', 'ports')
    release({ ok: false, resources: RESOURCES, confirm: { affected: [{ name: 'browser', labels: ['0'] }], revision: REV } })
    tree = await settle(m)
    expect([resInput(tree, 'name').props['value'], find(resForm(tree), byAttr('data-removed-busy', 'browser 0'))]).toEqual(['ports', null])
    expect(writes(m)).toEqual([])  // the superseded preview is never committed
    expect(get(tree, byAttr('aria-label', 'Edit browser')).props['disabled']).toBe(false)
  })

  // A replacement is committed only over the reading it was previewed from (busy reduction, busy removal, no busy slot).
  const STORE_DOWN = { ...RESOURCES, items: [], error: 'Live slot use is unavailable: resources.db is unreadable: DatabaseError' }
  const WIDE = { ...RESOURCES, items: [{ ...RESOURCES.items[0]!, slots: ['0', '1'], in_use: 2, busy: ['0', '1'] }, RESOURCES.items[1]!] }
  const OTHER_TAB = { ...WIDE, items: [...WIDE.items, { name: 'gpu', slots: ['0'], in_use: 0, queued: 0, busy: [], retiring: [], configured: true }] }
  const DRAINS: ResourcesConfirmV2 = { affected: [{ name: 'browser', labels: ['1'] }], revision: REV }
  const EDITS = {
    reduction: { start: (m: Mounted) => { edit(m, 'browser'); press(m, 'fewer-slots'); void (resForm(m.render()).props['onSubmit'] as (e: unknown) => void)(makeEvent()) }, kept: { browser: ['0'] } },
    removal: { start: (m: Mounted) => { edit(m, 'browser'); press(m, 'remove-resource'); press(m, 'confirm-remove') }, kept: {} },
  }
  const PORT = { port: ['10001', '10002'] }
  const committed = (m: Mounted) => writes(m).map(r => (r.body as { resources: unknown }).resources)
  const show = (m: Mounted, resources: PolicyResponse['resources']) => { answer({ policy: ok({ ...POLICY, resources }) }); m.render(); return m.render() }
  const finishBtn = (tree: unknown) => find(resForm(tree), byAttr('data-action', 'busy-finish'))
  const invoke = (node: HostNode) => (node.props['onClick'] as () => void)()  // the handler itself, past `disabled`

  for (const [kind, { start, kept }] of Object.entries(EDITS)) {
    test(`a busy ${kind} confirmation never commits over an unreadable or changed list; a fresh preview after recovery saves once`, async () => {
      let listed = WIDE
      const m = openResources((path, opts) => server(DRAINS, saved, listed)(path, opts), WIDE)
      start(m)
      let tree = await settle(m)
      const healthy = must(finishBtn(tree)).node
      expect(healthy.props['disabled']).toBe(false)
      tree = show(m, STORE_DOWN)
      const down = must(finishBtn(tree)).node
      expect([down.props['disabled'], normText(resForm(tree)).includes('Saving is off until the resource list loads')]).toEqual([true, true])
      expect(find(resSection(tree), byAttr('data-resource', 'port'))).not.toBeNull()  // the last good rows and the draft stay
      expect(resInput(tree, 'name').props['value']).toBe('browser')
      for (const node of [healthy, down]) invoke(node)
      tree = await settle(m)
      expect(committed(m)).toEqual([])
      listed = OTHER_TAB
      tree = show(m, OTHER_TAB)  // recovered, with another tab's resource: the old confirmation is gone, the draft is not
      expect([finishBtn(tree), resInput(tree, 'name').props['value'], normText(must(find(resForm(tree), byAttr('role', 'alert'))).node)]).toEqual([null, 'browser', 'The resource list changed since this edit was checked. Review it, then save again.'])
      for (const node of [healthy, down]) invoke(node)
      await settle(m)
      expect(committed(m)).toEqual([])
      if (kind === 'removal') { press(m, 'remove-resource'); press(m, 'confirm-remove') } else await saveResources(m)
      await settle(m)
      press(m, 'busy-finish')
      await settle(m)
      expect(committed(m)).toEqual([{ ...PORT, gpu: ['0'], ...kept }])
    })

    test(`a late ${kind} preview commits nothing, busy or not, once the list changed or became unreadable`, async () => {
      for (const confirm of [DRAINS, NO_BUSY]) {
        for (const next of [STORE_DOWN, OTHER_TAB]) {
          let release: (v: unknown) => void = () => undefined
          const late = new Promise(resolve => { release = resolve })
          const m = openResources((_p, opts) => (opts?.body as { confirmed?: boolean } | undefined)?.confirmed === false ? late : saved, WIDE)
          start(m)
          show(m, next)
          release({ ok: false, resources: WIDE, confirm })
          let tree = await settle(m)
          expect([committed(m), finishBtn(tree), resInput(tree, 'name').props['value']]).toEqual([[], null, 'browser'])
          tree = show(m, WIDE)  // back to the first list: still nothing automatic
          await settle(m)
          expect([committed(m), finishBtn(tree)]).toEqual([[], null])
        }
      }
    })
  }

  test('a list that failed and came back unchanged still needs a fresh preview, and live use alone never drops one', async () => {
    const m = openResources(server(DRAINS, saved, WIDE), WIDE)
    EDITS.reduction.start(m)
    await settle(m)
    show(m, STORE_DOWN)
    expect(finishBtn(show(m, WIDE))).toBeNull()
    await saveResources(m)
    const tree = show(m, { ...WIDE, items: WIDE.items.map(r => ({ ...r, queued: r.queued + 1 })) })
    expect(must(finishBtn(tree)).node.props['disabled']).toBe(false)
    press(m, 'busy-finish')
    await settle(m)
    expect(committed(m)).toEqual([{ ...PORT, browser: ['0'] }])
  })

  test('a preview the server answers over a list this page has not read yet is not committed, and the list reloads', async () => {
    const m = openResources(server(NO_BUSY, saved, OTHER_TAB), WIDE)
    EDITS.reduction.start(m)
    const tree = await settle(m)
    expect([committed(m), m.client.invalidated, resInput(tree, 'name').props['value']]).toEqual([[], ['factonio/v2/policy', 'factonio/v2/resources'], 'browser'])
  })

  test('the tab switch still saves alone while the list is unreadable', async () => {
    const m = openResources(server(), STORE_DOWN)
    ;(get(resSection(m.render()), n => n.props['role'] === 'switch').props['onChange'] as () => void)()
    await settle(m)
    expect(restLog(m).map(r => r.body)).toEqual([{ tab: true, confirmed: true }])
  })

  // The policy read itself failing (a host that keeps cached rows, or drops them), not a reading with its own error.
  const POLICY_503 = { status: 503, body: { detail: { code: 'store_unavailable', message: 'policy read failed' } } }
  const wide = { ...POLICY, resources: WIDE }
  const FAILED: Record<string, QueryResult> = {
    'cached rows': { data: wide, isLoading: false, isError: true, error: POLICY_503 },
    'dropped rows': { data: undefined, isLoading: false, isError: true, error: POLICY_503 },
    'an error in the reading': ok({ ...POLICY, resources: STORE_DOWN }),
  }
  const serve = (m: Mounted, policy: QueryResult) => { answer({ policy }); m.render(); return m.render() }
  const rowNames = (tree: unknown) => findAll(resSection(tree), n => n.props['data-resource'] !== undefined).map(h => h.node.props['data-resource'])
  const alertText = (tree: unknown) => normText(must(find(resSection(tree), byAttr('data-reading-error', 'true'))).node)
  const draftNote = (tree: unknown) => { const hit = find(resForm(tree), byAttr('data-draft-stale', 'true')); return hit === null ? null : normText(hit.node) }
  const submitOf = (tree: unknown) => { const form = resForm(tree); return () => { (form.props['onSubmit'] as (e: unknown) => void)(makeEvent()) } }

  for (const [how, failed] of Object.entries(FAILED)) {
    test(`failed policy read (${how}): save, removal and open confirmation handlers send nothing, before or after identical recovery`, async () => {
      const m = openResources(server(DRAINS, saved, WIDE), WIDE)
      edit(m, 'browser')
      const save = submitOf(press(m, 'fewer-slots'))
      const removal = must(find(press(m, 'remove-resource'), byAttr('data-action', 'confirm-remove'))).node
      let tree = serve(m, failed)
      const down = submitOf(tree)
      for (const run of [save, down, () => invoke(removal)]) { run(); await settle(m) }
      serve(m, ok(wide))
      for (const run of [save, down, () => invoke(removal)]) { run(); await settle(m) }
      expect(restLog(m)).toEqual([])  // not even a preview
      await saveResources(m)
      const confirm = must(finishBtn(m.render())).node
      expect(confirm.props['disabled']).toBe(false)
      tree = serve(m, failed)
      const off = must(finishBtn(tree)).node
      expect(off.props['disabled']).toBe(true)
      for (const node of [confirm, off]) { invoke(node); await settle(m) }
      expect(finishBtn(serve(m, ok(wide)))).toBeNull()
      for (const node of [confirm, off]) { invoke(node); await settle(m) }
      expect(committed(m)).toEqual([])
      await saveResources(m)
      serve(m, ok({ ...POLICY, resources: { ...WIDE, items: WIDE.items.map(r => ({ ...r, queued: r.queued + 1 })) } }))  // live use only
      press(m, 'busy-finish')
      await settle(m)
      expect(restLog(m).map(r => r.body)).toEqual([false, false, true].map(confirmed => ({ resources: { ...PORT, browser: ['0'] }, confirmed, ...(confirmed ? { revision: REV } : {}) })))
    })

    for (const [kind, { start, kept }] of Object.entries(EDITS)) {
      test(`failed policy read (${how}): a late ${kind} preview commits nothing, answered during it or after identical recovery`, async () => {
        for (const confirm of [DRAINS, NO_BUSY]) {
          for (const recovered of [false, true]) {
            let release: (v: unknown) => void = () => undefined
            const late = new Promise(resolve => { release = resolve })
            let first = true
            const m = openResources((path, opts) => {
              if (!first) return server(NO_BUSY, saved, WIDE)(path, opts)
              first = false
              return late
            }, WIDE)
            start(m)
            serve(m, failed)
            if (recovered) serve(m, ok(wide))
            release({ ok: false, resources: WIDE, confirm })
            await settle(m)
            const tree = serve(m, ok(wide))
            await settle(m)
            expect([committed(m), finishBtn(tree), restLog(m).length]).toEqual([[], null, 1])
            if (kind === 'removal') { press(m, 'remove-resource'); press(m, 'confirm-remove') } else await saveResources(m)
            await settle(m)
            expect(committed(m)).toEqual([{ ...PORT, ...kept }])  // a new preview with no busy slot saves once
          }
        }
      })
    }
  }

  // The server's own check: a list another session saved after the preview, which this page has not read yet.
  for (const [kind, { start, kept }] of Object.entries(EDITS)) {
    for (const [how, affected] of Object.entries({ 'busy, confirmed': DRAINS.affected, 'not busy, saved automatically': [] })) {
      test(`a ${kind} (${how}) the server finds stale keeps the draft, reloads the list and saves only after a new preview`, async () => {
        const NEWER = 'b'.repeat(64)
        let listed = WIDE
        let current = REV
        let elsewhere: () => void = () => { listed = OTHER_TAB; current = NEWER }
        const m = openResources((_path, opts) => {
          const body = opts?.body as { confirmed: boolean; revision?: string }
          if (!body.confirmed) {
            const answered = { ok: false, resources: listed, confirm: { affected, revision: current } }
            elsewhere()  // right after this preview
            return answered
          }
          return body.revision === current ? saved : Promise.reject({ status: 409, body: { detail: { code: 'conflict', message: 'Nothing was saved.' } } })
        }, WIDE)
        const confirmBusy = async () => { if (affected.length > 0) { press(m, 'busy-finish'); await settle(m) } }
        start(m)
        await settle(m)
        const old = affected.length > 0 ? must(finishBtn(m.render())).node : null
        await confirmBusy()
        let tree = m.render()
        const alert = (t: unknown) => normText(must(find(resForm(t), byAttr('role', 'alert'))).node)
        expect([alert(tree), finishBtn(tree), resInput(tree, 'name').props['value']]).toEqual(['The resource list changed since this edit was checked. Review it, then save again.', null, 'browser'])
        expect([m.client.invalidated, env.notifications]).toEqual([['factonio/v2/policy', 'factonio/v2/resources'], []])
        if (old !== null) invoke(old)
        await settle(m)
        tree = show(m, OTHER_TAB)
        await settle(m)
        expect(restLog(m).map(r => (r.body as { confirmed: boolean }).confirmed)).toEqual([false, true])  // never sent again on its own
        elsewhere = () => undefined
        if (kind === 'removal') { if (affected.length > 0) press(m, 'remove-resource'); press(m, 'confirm-remove') } else await saveResources(m)
        await settle(m)
        await confirmBusy()
        expect(writes(m).slice(1).map(r => r.body)).toEqual([{ resources: { ...PORT, gpu: ['0'], ...kept }, revision: NEWER, confirmed: true }])
        expect(env.notifications.length).toBe(1)
      })
    }
  }

  test('a server too old to check a save gets none: no slot name is built and no replacement is sent', async () => {
    const { max_slots: _m, ...older } = RESOURCES
    const m = openResources(server(), older as typeof RESOURCES)
    let tree = edit(m, 'port')
    expect([saveBtn(tree).props['disabled'], barHint(tree)]).toEqual([true, "Saving is off: this host's Factonio is too old to check an edit against the current list. Update it."])
    await saveResources(m)
    expect(restLog(m)).toEqual([])
    const unchecked = openResources(server({ affected: [] } as unknown as ResourcesConfirmV2))
    edit(unchecked, 'port')
    tree = await saveResources(unchecked)
    expect([writes(unchecked), normText(must(find(resForm(tree), byAttr('role', 'alert'))).node).startsWith('Saving is off')]).toEqual([[], true])
  })

  test('a resource takes up to the served number of slots, numbered or named; more is kept as typed, never expanded, clamped or sent', async () => {
    const m = openResources(server())
    const count = (t: unknown) => resInput(t, 'count').props['value']
    const limit = (t: unknown) => { const hit = find(resForm(t), byAttr('data-count-limit', 'true')); return hit === null ? null : normText(hit.node) }
    const more = (t: unknown) => get(resForm(t), byAttr('data-action', 'more-slots')).props['disabled']
    const setCount = (value: string) => { type(m.render(), 'count', value); return m.render() }
    press(m, 'add-resource')
    type(m.render(), 'name', 'pool')
    let tree = setCount('4095')
    expect([more(tree), limit(tree)]).toEqual([false, null])
    tree = press(m, 'more-slots')
    expect([count(tree), more(tree), chips(tree), saveBtn(tree).props['disabled']]).toEqual(['4096', true, ['0', '1', '2', '… 4092 more …', '4095'], false])
    tree = naming(m, 'named')
    expect([named(tree).length, saveBtn(tree).props['disabled']]).toEqual([4096, false])
    type(tree, 'slot-0', 'first')
    for (const [typed, shown] of [['4097', '4097'], ['1000000000', '1000000000'], ['1e9', '1000000000'], ['9007199254740991', '9007199254740991']] as const) {
      tree = setCount(typed)
      expect([count(tree), limit(tree), named(tree), saveBtn(tree).props['disabled'], barHint(tree)]).toEqual([shown, 'A resource can have at most 4,096 slots.', [], true, 'Lower the number of slots to continue.'])
      naming(m, 'numbered')
      expect(find(resForm(m.render()), hasCls('fc2-res-chips'))).toBeNull()
      naming(m, 'named')
      await saveResources(m)
    }
    expect(setCount('1e400') && count(m.render())).toBe('9007199254740991')  // not a number of slots: the draft is unchanged
    expect(restLog(m)).toEqual([])
    tree = setCount('4096')
    expect([limit(tree), named(tree)[0]]).toEqual([null, 'first'])
    await saveResources(m)
    const { pool } = committed(m)[0] as { pool: string[] }
    expect([pool.length, pool[0], pool[1], pool[4095]]).toEqual([4096, 'first', '1', '4095'])
  })

  test('a preview answered right after a failed read is on show, before its passive effects run, commits nothing', async () => {
    let release: (v: unknown) => void = () => undefined
    const late = new Promise(resolve => { release = resolve })
    const m = openResources((_p, opts) => (opts?.body as { confirmed?: boolean } | undefined)?.confirmed === false ? late : saved, WIDE)
    EDITS.reduction.start(m)
    m.render()
    env.hooks.holdPassive = true
    serve(m, FAILED['cached rows']!)
    release({ ok: false, resources: WIDE, confirm: NO_BUSY })
    await settle(m)
    env.hooks.holdPassive = false
    await settle(m)
    expect([restLog(m).length, committed(m)]).toEqual([1, []])
  })

  test('an unreadable list withdraws an open removal question: once it is back, removing is asked for again', () => {
    const m = openResources(undefined, WIDE)
    const asking = (tree: unknown) => find(resForm(tree), byAttr('data-action', 'confirm-remove')) !== null
    edit(m, 'browser')
    expect(asking(press(m, 'remove-resource'))).toBe(true)
    let tree = serve(m, FAILED['cached rows']!)
    expect([asking(tree), saveBtn(tree).props['disabled'], get(resForm(tree), byAttr('data-action', 'remove-resource')).props['disabled']]).toEqual([false, true, true])
    tree = serve(m, ok(wide))
    expect([asking(tree), saveBtn(tree).props['disabled'], get(resForm(tree), byAttr('data-action', 'remove-resource')).props['disabled']]).toEqual([false, false, false])
    expect(m.rests).toEqual([])
  })

  test('a policy refresh that drops its cache keeps the draft and rows while loading, failing and recovering, and writes nothing', async () => {
    const m = openResources(server(NO_BUSY, saved, OTHER_TAB), WIDE)
    let tree = edit(m, 'browser')
    type(tree, 'name', 'my_draft')
    tree = press(m, 'more-slots')
    const draft = (t: unknown) => [resInput(t, 'name').props['value'], resInput(t, 'count').props['value'], rowNames(t)]
    const kept = ['my_draft', '3', ['port']]
    expect(draft(tree)).toEqual(kept)
    const body = (t: unknown) => get(resSection(t), hasCls('fc2-res-body')).props['data-stale']
    tree = serve(m, LOADING)
    expect([draft(tree), body(tree), saveBtn(tree).props['disabled'], find(resSection(tree), byAttr('data-reading-error', 'true'))]).toEqual([kept, 'true', true, null])
    expect(normText(resSection(tree))).toContain('Reading the resource list again. Showing the last good reading.')
    await saveResources(m)
    tree = serve(m, FAILED['dropped rows']!)
    expect([draft(tree), body(tree), saveBtn(tree).props['disabled']]).toEqual([kept, 'true', true])
    expect(alertText(tree)).toBe("Couldn't refresh: policy read failed Showing the last good reading; retrying.")
    serve(m, LOADING)
    tree = serve(m, ok({ ...POLICY, resources: OTHER_TAB }))
    expect([draft(tree), body(tree), draftNote(tree), saveBtn(tree).props['disabled']]).toEqual([['my_draft', '3', ['port', 'gpu']], 'false', null, false])
    await settle(m)
    expect(restLog(m)).toEqual([])
    await saveResources(m)
    expect(committed(m)).toEqual([{ ...PORT, gpu: ['0'], my_draft: ['0', '1', '2'] }])
  })

  test('a first failed policy read, a failed refresh over opened cached rows and a kept empty list are told apart', () => {
    const none = { ...POLICY, resources: { ...RESOURCES, items: [] } }
    const EMPTY = 'No shared resources are configured.'
    answer({ policy: FAILED['dropped rows']! })
    expect(normText(get(mountRepos('&section=policy').tree(), byAttr('data-state', 'error')))).toBe('policy read failed')
    answer({ policy: FAILED['cached rows']! })  // opened over a cache whose refresh already failed
    const late = mountRepos('&section=policy')
    expect([rowNames(late.tree()), alertText(late.tree()).startsWith("Couldn't refresh: policy read failed")]).toEqual([['browser', 'port'], true])
    let tree = serve(late, ok(none))
    expect(normText(resSection(tree))).toContain(EMPTY)
    for (const state of [LOADING, FAILED['dropped rows']!, { ...FAILED['cached rows']!, data: none }]) {
      tree = serve(late, state)
      expect(normText(resSection(tree))).not.toContain(EMPTY)
    }
  })

  test('a paused change feed alone is not a failed policy read: a healthy list still saves', async () => {
    const answers = server(NO_BUSY, saved, WIDE)
    answer({ status: ok({ capabilities: ['v2_repos', 'v2_policy', 'v2_events'], attention: null }), policy: ok(wide) })
    const m = mountRepos('&section=policy', (path, opts) => (path.startsWith('/v2/events') ? Promise.reject(new Error('feed down')) : answers(path, opts)))
    m.render()
    let tree = await settle(m)
    expect(normText(tree)).toContain('Live updates paused')
    expect(find(resSection(tree), byAttr('data-reading-error', 'true'))).toBeNull()
    edit(m, 'browser')
    tree = press(m, 'fewer-slots')
    expect(saveBtn(tree).props['disabled']).toBe(false)
    await saveResources(m)
    expect(restLog(m).filter(r => r.path === '/v2/resources').map(r => (r.body as { confirmed: boolean }).confirmed)).toEqual([false, true])
  })

  test('the tab switch still saves alone while the policy read fails', async () => {
    const m = openResources(server())
    ;(get(resSection(serve(m, FAILED['cached rows']!)), n => n.props['role'] === 'switch').props['onChange'] as () => void)()
    await settle(m)
    expect(restLog(m).map(r => r.body)).toEqual([{ tab: true, confirmed: true }])
  })

  test('a resource removed elsewhere while draining shows its Removed row beside the one kept draft, which warns before adding it back', async () => {
    const GONE = { name: 'browser', slots: [], in_use: 1, queued: 0, busy: ['1'], retiring: ['1'], configured: false }
    const draining = { ...WIDE, items: [GONE, WIDE.items[1]!] }
    const WARNING = 'browser is no longer configured; saving adds it back.'
    const m = openResources(server(NO_BUSY, saved, draining), WIDE)
    edit(m, 'browser')
    press(m, 'more-slots')
    let tree = show(m, draining)
    expect([rowNames(tree), findAll(tree, byAttr('data-resources-editor', 'true')).length]).toEqual([['browser', 'port'], 1])
    expect(normText(get(resSection(tree), byAttr('data-resource', 'browser')))).toBe('browser 1 Removed · 1 removed slot finishing')
    expect([draftNote(tree), resInput(tree, 'count').props['value'], normText(get(resForm(tree), n => n.type === 'h4'))]).toEqual([WARNING, '3', 'Edit browser'])
    expect(find(tree, byAttr('data-action', 'add-resource'))).not.toBeNull()
    tree = show(m, { ...draining, items: [draining.items[1]!] })  // the last holder left: no row, same warning
    expect([rowNames(tree), draftNote(tree), resInput(tree, 'count').props['value']]).toEqual([['port'], WARNING, '3'])
    tree = show(m, draining)
    expect(restLog(m)).toEqual([])
    edit(m, 'port')  // an unrelated edit never restores it
    press(m, 'fewer-slots')
    await saveResources(m)
    expect(committed(m)).toEqual([{ port: ['10001'] }])
    show(m, WIDE)
    edit(m, 'browser')
    tree = show(m, draining)
    expect(draftNote(tree)).toBe(WARNING)
    await saveResources(m)  // deliberate, after the warning
    expect(committed(m).slice(1)).toEqual([{ ...PORT, browser: ['0', '1'] }])
    tree = show(m, WIDE)
    expect(draftNote(edit(m, 'browser'))).toBeNull()
  })

  test('a renamed draft of a removed resource warns that saving adds only the new name, and does exactly that', async () => {
    const GONE = { name: 'port', slots: [], in_use: 1, queued: 0, busy: ['10001'], retiring: ['10001'], configured: false }
    const draining = { ...WIDE, items: [WIDE.items[0]!, GONE] }
    const m = openResources(server(NO_BUSY, saved, draining), WIDE)
    type(edit(m, 'port'), 'name', 'ports')
    let tree = show(m, draining)
    expect([rowNames(tree), draftNote(tree)]).toEqual([['browser', 'port'], 'port is no longer configured; saving adds ports, not port.'])
    expect(normText(get(resSection(tree), byAttr('data-resource', 'port')))).toBe('port 10001 Removed · 1 removed slot finishing')
    const noteFor = (name: string) => { type(m.render(), 'name', name); return draftNote(m.render()) }
    expect(['port', ' port ', '', 'browser', 'ports'].map(noteFor)).toEqual([
      'port is no longer configured; saving adds it back.', 'port is no longer configured; saving adds it back.',
      'port is no longer configured.', 'port is no longer configured.', 'port is no longer configured; saving adds ports, not port.',
    ])
    tree = m.render()
    expect([resInput(tree, 'name').props['value'], restLog(m)]).toEqual(['ports', []])
    await saveResources(m)
    expect(committed(m)).toEqual([{ browser: WIDE.items[0]!.slots, ports: ['10001', '10002'] }])
  })

  test('Cancel and Escape drop the form', () => {
    const m = openResources()
    let tree = edit(m, 'browser')
    type(tree, 'name', 'gpu')
    press(m, 'cancel-resources')
    expect(find(m.render(), byAttr('data-resources-editor', 'true'))).toBeNull()
    tree = edit(m, 'browser')
    expect(resInput(tree, 'name').props['value']).toBe('browser')
    const ev = makeEvent('Escape')
    ;(resForm(tree).props['onKeyDown'] as (e: unknown) => void)(ev)
    expect([find(m.render(), byAttr('data-resources-editor', 'true')), ev.prevented]).toEqual([null, true])
  })

  test('the owner switch PUTs only the Resources tab flag; an open link shows while it is on', async () => {
    const m = openResources(server())
    const toggle = (tree: unknown) => get(resSection(tree), n => n.props['role'] === 'switch')
    let tree = m.render()
    expect([toggle(tree).props['checked'], find(resSection(tree), n => n.type === 'a')]).toEqual([false, null])
    ;(toggle(tree).props['onChange'] as () => void)()
    await settle(m)
    expect(restLog(m)).toEqual([{ path: '/v2/resources', method: 'PUT', body: { tab: true, confirmed: true } }])
    expect(env.notifications).toEqual([{ kind: 'success', message: 'Resources tab shown' }])
    tree = openResources(undefined, { ...RESOURCES, tab: true }).tree()
    expect([toggle(tree).props['checked'], get(resSection(tree), n => n.type === 'a').props['href']]).toEqual([true, '/factonio?tab=resources'])
  })
})

describe('Resources tab (GET /v2/resources)', () => {
  const now = Date.now() / 1000
  const user = (card_id: string | null, title: string, workstream: string, minutes: number) => ({ card_id, title, workstream, hook: 'e2e', repo: 'acme/web', since: now - minutes * 60 })
  const BOARD = { tab: true, error: null, items: [
    { name: 'browser', slots: [{ label: '0', holder: user('t_1', 'Build: checkout', 'checkout', 3) }], queue: [{ ...user('t_2', '', '', 1), needed: 1 }, { ...user(null, '', '', 0), needed: 2 }], retiring: [{ label: '1', holder: user('t_3', 'Verify: search', 'search', 9) }], in_use: 2, queued: 2 },
    { name: 'port', slots: [{ label: '10001', holder: null }], retiring: [], queue: [], in_use: 0, queued: 0 },
    { name: 'gpu', slots: [], retiring: [{ label: '0', holder: user('t_4', 'Verify: gpu', 'gpu', 2) }, { label: '1', holder: user('t_4', 'Verify: gpu', 'gpu', 2) }], queue: [], in_use: 2, queued: 0 },
  ] }
  function openTab(board: unknown) {
    answer({ resources: ok(board) })
    const m = mountArea('page')
    setLocation('#/factonio?tab=resources')
    return { ...m, tree: () => { m.render(); return m.render() } }
  }
  const tabs = (tree: unknown) => findAll(tree, n => n.props['role'] === 'tab').map(h => h.node.props['data-tab'])

  test('stays hidden (and the route falls back) until the owner turns it on', () => {
    const tree = openTab({ ...BOARD, tab: false }).tree()
    expect(tabs(tree)).toEqual(['work', 'ledger', 'insights', 'settings'])
    expect(find(tree, byAttr('data-resource-detail', 'browser'))).toBeNull()
  })

  test('shows who holds each slot and the FIFO queue, linked to the Workstream', () => {
    const m = openTab(BOARD)
    let tree = m.tree()
    expect(tabs(tree)).toEqual(['work', 'ledger', 'insights', 'resources', 'settings'])
    expect(findAll(tree, n => n.props['role'] === 'option').map(h => normText(h.node))).toEqual(['browser 2/1 in use · 2 waiting', 'port 0/1 in use', 'gpu Removed · 2 in use'])  // the server's counts
    const detail = get(tree, byAttr('data-resource-detail', 'browser'))
    expect(normText(get(detail, hasCls('fc2-res-slot')))).toBe('0 Build: checkout acme/web · hook e2e · 3m ago')
    expect(get(detail, n => n.type === 'a').props['href']).toBe('/factonio?tab=work&ws=checkout')
    expect(findAll(get(detail, n => n.type === 'ol'), n => n.type === 'li').map(h => normText(h.node))).toEqual([
      't_2 acme/web · hook e2e · 1m ago', 'A hook run outside a Card acme/web · hook e2e · just now needs 2 slots',
    ])
    expect(findAll(get(detail, byAttr('aria-label', 'browser removed slots')), n => n.type === 'li').map(h => normText(h.node))).toEqual(['1 Verify: search acme/web · hook e2e · 9m ago'])
    click(tree, get(tree, byAttr('data-resource', 'port')))
    tree = m.tree()
    expect(normText(get(get(tree, byAttr('data-resource-detail', 'port')), hasCls('fc2-res-slot')))).toBe('10001 Free')
  })

  test('only a resource whose removed slots are still held reads Removed; one that is only asked for is not configured', () => {
    const asked = { name: 'gpu', slots: [], retiring: [], in_use: 0, queued: 1, queue: [{ ...BOARD.items[0]!.queue[0]!, needed: 1 }] }
    const draining = BOARD.items.find(r => r.name === 'gpu')!
    const said = (items: unknown[]) => findAll(openTab({ ...BOARD, items }).tree(), n => n.props['role'] === 'option').map(h => normText(h.node))
    expect(said([asked])).toEqual(['gpu Not configured · 1 waiting'])
    expect(said([{ ...draining, queued: 1 }])).toEqual(['gpu Removed · 2 in use · 1 waiting'])
    expect(said([{ ...asked, slots: [{ label: '0', holder: null }] }])).toEqual(['gpu 0/1 in use · 1 waiting'])
  })

  test('reloads when the tab opens and polls every 3 s while it is open', () => {
    openTab(BOARD).tree()
    expect(env.client.invalidated).toEqual(['factonio/v2/resources'])
    expect(env.queries.filter(q => q.key.join('/') === 'factonio/v2/resources').map(q => q.interval)).toContain(3000)
  })

  test('an open tab keeps its last reading, its polling and the tab itself through a refresh error, then recovers', () => {
    let state: QueryResult = ok(BOARD)
    const table = (key: string): QueryResult | undefined => ({ status: ok({ capabilities: ['v2_repos', 'v2_policy', 'v2_resources', 'v2_resources_write'], attention: null }), repos: ok(REPOS), policy: ok(POLICY), resources: state } as Record<string, QueryResult>)[key]
    env.queryData = { v2: (o: UseQueryOptions<unknown>) => table(String(o.queryKey[2])) ?? LOADING }
    const m = mountArea('page')
    setLocation('#/factonio?tab=resources')
    const tree = () => { m.render(); return m.render() }
    tree()
    state = { data: undefined, isLoading: false, isError: true, error: { status: 503, body: { detail: { code: 'store_unavailable', message: 'resources.db is unreadable.' } } } }
    let t = tree()
    const selected = (x: unknown) => get(x, n => n.props['role'] === 'tab' && n.props['aria-selected'] === 'true').props['data-tab']
    expect([tabs(t), selected(t)]).toEqual([['work', 'ledger', 'insights', 'resources', 'settings'], 'resources'])
    expect(find(t, byAttr('data-resource-detail', 'browser'))).not.toBeNull()  // last good content
    expect(normText(get(t, byAttr('data-refresh-error', 'true')))).toBe("Couldn't refresh: resources.db is unreadable. Showing the last reading; retrying.")
    expect(env.queries.filter(q => q.key.join('/') === 'factonio/v2/resources').map(q => q.interval)).toContain(3000)  // still polling
    state = ok({ ...BOARD, items: [BOARD.items[1]] })
    t = tree()
    expect([find(t, byAttr('data-refresh-error', 'true')), selected(t), find(t, byAttr('data-resource-detail', 'port')) !== null]).toEqual([null, 'resources', true])
    expect(m.rests).toEqual([])  // reading never writes
  })

  test('a reading carrying its own error keeps the last good board, stale, under that error, then recovers', () => {
    const CONFIG = 'settings.resources.browser must be a positive integer'
    let state: QueryResult = ok({ tab: true, error: CONFIG, items: [] })
    const table = (key: string): QueryResult | undefined => ({ status: ok({ capabilities: ['v2_repos', 'v2_policy', 'v2_resources'], attention: null }), repos: ok(REPOS), policy: ok(POLICY), resources: state } as Record<string, QueryResult>)[key]
    env.queryData = { v2: (o: UseQueryOptions<unknown>) => table(String(o.queryKey[2])) ?? LOADING }
    const m = mountArea('page')
    setLocation('#/factonio?tab=resources')
    const tree = () => { m.render(); return m.render() }
    const board = (t: unknown) => get(t, hasCls('fc2-res-board'))
    const reading = (t: unknown) => find(t, byAttr('data-reading-error', 'true'))
    let t = tree()  // a first reading in error: the error alone, never "none configured" nor a stale board
    expect([normText(must(reading(t)).node), board(t).props['data-stale'], find(t, byAttr('data-resource-detail', 'browser'))]).toEqual([CONFIG, 'false', null])
    expect(normText(board(t))).not.toContain('No shared resources are configured')
    state = ok(BOARD)
    t = tree()
    expect([reading(t), board(t).props['data-stale'], find(t, byAttr('data-resource-detail', 'browser')) !== null]).toEqual([null, 'false', true])
    state = ok({ tab: true, error: CONFIG, items: [] })
    t = tree()
    expect(find(t, byAttr('data-resource-detail', 'browser'))).not.toBeNull()  // the last good holders and queue stay
    expect(normText(get(t, byAttr('data-resource-detail', 'browser')))).toContain('t_2 acme/web · hook e2e')
    expect([normText(must(reading(t)).node), board(t).props['data-stale']]).toEqual([`${CONFIG} Showing the last good reading; retrying.`, 'true'])
    expect(env.queries.filter(q => q.key.join('/') === 'factonio/v2/resources').map(q => q.interval)).toContain(3000)  // still polling
    state = { data: undefined, isLoading: false, isError: true, error: { status: 503, body: { detail: { code: 'store_unavailable', message: 'resources.db is unreadable.' } } } }
    t = tree()  // a failed request over it: still the last good board, the request error shown
    expect([find(t, byAttr('data-resource-detail', 'browser')) !== null, find(t, byAttr('data-refresh-error', 'true')) !== null]).toEqual([true, true])
    state = ok({ ...BOARD, items: [BOARD.items[1]] })
    t = tree()  // recovery replaces the retained board
    expect([reading(t), find(t, byAttr('data-refresh-error', 'true')), board(t).props['data-stale'], find(t, byAttr('data-resource-detail', 'port')) !== null, find(t, byAttr('data-resource-detail', 'browser'))]).toEqual([null, null, 'false', true, null])
    expect(m.rests).toEqual([])  // reading never writes
  })

  test('no resources points to Settings', () => {
    expect(normText(get(openTab({ tab: true, error: null, items: [] }).tree(), hasCls('fc2-res-board')))).toContain('No shared resources are configured. Add one in Settings')
  })
})
