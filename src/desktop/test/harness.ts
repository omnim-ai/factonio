// Minimal Bun render harness for src/desktop/ rendered tests (verification code; never bundled).
//
// `mock.module` replaces `react`, `react/jsx-runtime` and `@hermes/plugin-sdk` with in-memory
// stubs before the plugin entry is imported, so components run as plain functions: `expand()`
// renders an element tree into host nodes, hooks keep state per component path across renders
// (setState in a handler shows up on the next `render()`), and queries answer from `queryData`.
// `renderDirty()` re-invokes only components whose state changed (and their subtrees), reusing the
// cached output of clean ancestors, so tests can assert which components a state update re-renders.
// Every mount's effect cleanups run when its test (or describe / file) ends: no leaked intervals.
import { afterAll, mock } from 'bun:test'
import type { PluginContext, PluginContribution, PluginRestOptions, QueryKey, UseQueryOptions } from '@hermes/plugin-sdk'

export type Props = Record<string, unknown>
type Component = (props: Props) => unknown

/** An expanded host element: `type` is a tag name (or `fragment`), children are expanded too. */
export interface HostNode {
  readonly type: string
  readonly props: Props
  readonly key: string | null
}

export interface Hit {
  readonly node: HostNode
  readonly anc: readonly HostNode[]
}

interface Element {
  readonly type: string | Component
  readonly props: Props
  readonly key: string | null
}

// --- hooks ------------------------------------------------------------------------------------

type Deps = readonly unknown[] | undefined
interface DepsSlot { deps: Deps; value?: unknown; cleanup?: (() => void) | undefined }

const sameDeps = (a: Deps, b: Deps): boolean =>
  a !== undefined && b !== undefined && a.length === b.length && a.every((d, i) => Object.is(d, b[i]))

const ownerOf = (slotKey: string): string => slotKey.slice(0, slotKey.lastIndexOf('#'))

/** Path-keyed hook slots persisted across renders of one mount, like React state identity. */
export class Hooks {
  readonly store = new Map<string, unknown>()
  /** Times each component (by function name) was invoked. */
  readonly renderCounts = new Map<string, number>()
  /** Component paths whose state changed since the last render pass. */
  readonly dirty = new Set<string>()
  /** Each component path's last returned element tree, reused by `renderDirty` for clean components. */
  readonly outputs = new Map<string, unknown>()
  private readonly effects = new Set<string>()
  private readonly visited = new Set<string>()
  private pending: (() => unknown)[] = []
  private path = 'root'
  private idx = 0

  private slot(): string {
    return `${this.path}#${this.idx++}`
  }

  useState<T>(init: T | (() => T)): [T, (v: T | ((prev: T) => T)) => void] {
    const k = this.slot()
    if (!this.store.has(k)) this.store.set(k, typeof init === 'function' ? (init as () => T)() : init)
    const set = (v: T | ((prev: T) => T)) => {
      if (!this.store.has(k)) return
      const prev = this.store.get(k) as T
      const next = typeof v === 'function' ? (v as (prev: T) => T)(prev) : v
      if (Object.is(prev, next)) return
      this.store.set(k, next)
      this.dirty.add(ownerOf(k))
    }
    return [this.store.get(k) as T, set]
  }

  useRef<T>(init: T): { current: T } {
    const k = this.slot()
    if (!this.store.has(k)) this.store.set(k, { current: init })
    return this.store.get(k) as { current: T }
  }

  /** Re-run on a deps change, first calling the previous run's cleanup; unmount runs the last cleanup. */
  useEffect(fn: () => unknown, deps?: Deps): void {
    const k = this.slot()
    this.effects.add(k)
    const prev = this.store.get(k) as DepsSlot | undefined
    const slot: DepsSlot = { deps, cleanup: prev?.cleanup }
    this.store.set(k, slot)
    if (prev !== undefined && sameDeps(deps, prev.deps)) return
    this.pending.push(() => {
      slot.cleanup?.()
      const out = fn()
      slot.cleanup = typeof out === 'function' ? out as () => void : undefined
    })
  }

  useMemo<T>(fn: () => T, deps?: Deps): T {
    const k = this.slot()
    const prev = this.store.get(k) as DepsSlot | undefined
    if (prev !== undefined && sameDeps(deps, prev.deps)) return prev.value as T
    const value = fn()
    this.store.set(k, { deps, value })
    return value
  }

  /** Run queued effects after refs are attached (React's commit phase). */
  flush(): void {
    const queue = this.pending
    this.pending = []
    for (const fn of queue) fn()
  }

  private drop(k: string): void {
    const slot = this.store.get(k) as DepsSlot | undefined
    this.store.delete(k)
    if (!this.effects.delete(k)) return
    const cleanup = slot?.cleanup
    if (slot) slot.cleanup = undefined
    cleanup?.()
  }

  /** Drop hook state of components not rendered this pass, running their effect cleanups (unmount). */
  gc(): void {
    for (const k of [...this.store.keys()]) if (!this.visited.has(ownerOf(k))) this.drop(k)
    for (const p of [...this.outputs.keys()]) if (!this.visited.has(p)) this.outputs.delete(p)
    this.visited.clear()
  }

  /** Unmount everything: run every effect cleanup and forget all state. */
  unmount(): void {
    this.pending = []
    for (const k of [...this.store.keys()]) this.drop(k)
    this.outputs.clear()
    this.dirty.clear()
  }

  /** Count one invocation of the component `name`. */
  rendered(name: string): void {
    this.renderCounts.set(name, (this.renderCounts.get(name) ?? 0) + 1)
  }

  enter(path: string): [string, number] {
    const prev: [string, number] = [this.path, this.idx]
    this.path = path
    this.idx = 0
    this.visited.add(path)
    return prev
  }

  leave(prev: [string, number]): void {
    [this.path, this.idx] = prev
  }
}

// --- mocked host modules ------------------------------------------------------------------------

export interface QueryResult {
  data?: unknown
  isLoading?: boolean
  isError?: boolean
  error?: unknown
  refetch?: () => unknown
  dataUpdatedAt?: number
}
export type QueryAnswer = QueryResult | ((opts: UseQueryOptions<unknown>) => QueryResult)

export interface RecordedQuery {
  readonly key: QueryKey
  readonly enabled: boolean
  readonly fn: UseQueryOptions<unknown>['queryFn']
  readonly interval: UseQueryOptions<unknown>['refetchInterval']
}

export interface FakeQueryClient {
  readonly invalidated: string[]
  invalidateQueries(filters: { queryKey: QueryKey }): Promise<void>
}

const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }

/** Mutable per-test state the mocked modules read; `mountPane` resets the per-mount parts. */
export const env = {
  hooks: new Hooks(),
  focused: null as string | null,
  /** What `host.paneVisibility` reports for the right-sidebar pane. */
  paneVisible: true,
  notifications: [] as unknown[],
  navigations: [] as string[],
  /** Answers by `queryKey[1]` (`cards`, `trail`, ...); anything else stays loading. */
  queryData: {} as Record<string, QueryAnswer>,
  queries: [] as RecordedQuery[],
  client: makeClient(),
}

export function makeClient(): FakeQueryClient {
  const invalidated: string[] = []
  return { invalidated, invalidateQueries: ({ queryKey }) => { invalidated.push(queryKey.join('/')); return Promise.resolve() } }
}

const atom = <T>(get: () => T) => ({ get, subscribe: () => () => undefined })

/** The mocked `host`; patch fields for one test with `patchHost`. */
export const host: Record<string, unknown> = {
  navigate: (p: string) => { env.navigations.push(p) },
  notify: (n: unknown) => { env.notifications.push(n); return 'n' },
  composer: { submit: () => true },
  revealPane: () => undefined,
  paneVisibility: () => atom(() => env.paneVisible),
  state: { focusedStoredSessionId: atom(() => env.focused), focusedSessionId: atom(() => env.focused) },
}

/** Override `host` fields (e.g. `composer`, `revealPane`); the returned function restores them. */
export function patchHost(over: Record<string, unknown>): () => void {
  const prev = Object.keys(over).map(k => [k, Object.hasOwn(host, k), host[k]] as const)
  Object.assign(host, over)
  return () => {
    for (const [k, had, v] of prev) {
      if (had) host[k] = v
      else Reflect.deleteProperty(host, k)
    }
  }
}

function useQuery(opts: UseQueryOptions<unknown>): QueryResult {
  env.queries.push({ key: opts.queryKey, enabled: opts.enabled !== false, fn: opts.queryFn, interval: opts.refetchInterval })
  const name = String(opts.queryKey[1])
  // A suite injecting only legacy `cards` keeps exercising the pre-`/workstreams` fallback path.
  const answer = env.queryData[name] ?? (name === 'workstreams' ? env.queryData['cards'] : undefined)
  if (answer === undefined) return LOADING
  return typeof answer === 'function' ? answer(opts) : answer
}

const isAtom = (v: unknown): v is { get: () => unknown } =>
  typeof v === 'object' && v !== null && typeof (v as { get?: unknown }).get === 'function'

const jsx = (type: string | Component, props: Props | null, key?: unknown): Element =>
  ({ type, props: props ?? {}, key: key === undefined || key === null ? null : String(key) })

mock.module('react', () => ({
  useState: (init: unknown) => env.hooks.useState(init),
  useRef: (init: unknown) => env.hooks.useRef(init),
  useEffect: (fn: () => unknown, deps?: Deps) => { env.hooks.useEffect(fn, deps) },
  useMemo: (fn: () => unknown, deps?: Deps) => env.hooks.useMemo(fn, deps),
}))
mock.module('react/jsx-runtime', () => ({ jsx, jsxs: jsx, Fragment: 'fragment' }))
mock.module('react/jsx-dev-runtime', () => ({ jsxDEV: jsx, Fragment: 'fragment' }))
mock.module('@hermes/plugin-sdk', () => ({
  ROUTES_AREA: 'routes',
  SIDEBAR_NAV_AREA: 'sidebar-nav',
  PALETTE_AREA: 'palette',
  PANES_AREA: 'panes',
  STATUSBAR_AREAS: { left: 'statusbar-left', right: 'statusbar-right' },
  TRANSCRIPT_DIRECTIVE_AREA: 'transcript-directive',
  EmptyState: (p: Props) => jsx('div', { children: [p['title'], p['description']] }),
  host,
  useQuery,
  useQueryClient: () => env.client,
  useValue: (v: unknown) => (isAtom(v) ? v.get() : v),
}))

Object.defineProperty(globalThis, 'document', {
  value: { createElement: () => ({ textContent: '', remove: () => undefined }), head: { appendChild: () => undefined } },
  configurable: true,
  writable: true,
})

interface Plugin { register(ctx: PluginContext): void }
export const plugin: Plugin = ((await import('../index')) as { default: Plugin }).default

// --- rendering ----------------------------------------------------------------------------------

const isElement = (v: unknown): v is Element => typeof v === 'object' && v !== null && 'type' in v && 'props' in v

function childPath(p: string, n: unknown, i: number): string {
  const key = isElement(n) ? n.key ?? n.props['key'] : undefined
  return `${p}[${key === undefined || key === null ? i : `k:${String(key)}`}]`
}

/** The dirty component paths a `renderDirty` pass re-invokes; null while every component renders. */
let dirtyPass: ReadonlySet<string> | null = null

function renderComponent(el: Element & { type: Component }, p: string, force: boolean): unknown {
  const hooks = env.hooks
  const name = el.type.name || 'anon'
  const path = `${p}/${name}`
  const call = force || dirtyPass === null || dirtyPass.has(path) || !hooks.outputs.has(path)
  const prev = hooks.enter(path)
  let out: unknown
  try {
    out = call ? el.type(el.props) : hooks.outputs.get(path)
  } finally { hooks.leave(prev) }
  if (call) {
    hooks.rendered(name)
    hooks.outputs.set(path, out)
  }
  return expand(out, path, call)
}

/**
 * Render an element tree into host nodes, running function components with the current hooks.
 * During a `renderDirty` pass a clean component (not `force`d by a re-rendered ancestor) reuses
 * its cached output instead of being invoked.
 */
export function expand(node: unknown, p = 'root', force = false): unknown {
  if (node === null || node === undefined || typeof node === 'boolean') return null
  if (Array.isArray(node)) return node.map((n: unknown, i) => expand(n, childPath(p, n, i), force))
  if (!isElement(node)) return node
  if (typeof node.type === 'function') return renderComponent(node as Element & { type: Component }, p, force)
  const props = { ...node.props, children: expand(node.props['children'], `${p}/${node.type}`, force) }
  return { type: node.type, props, key: node.key }
}

const isHost = (v: unknown): v is HostNode => isElement(v) && typeof v.type === 'string'

export function walk(node: unknown, visit: (n: HostNode, anc: readonly HostNode[]) => void, anc: readonly HostNode[] = []): void {
  if (Array.isArray(node)) {
    for (const n of node) walk(n, visit, anc)
    return
  }
  if (!isHost(node)) return
  visit(node, anc)
  walk(node.props['children'], visit, [...anc, node])
}

export function findAll(tree: unknown, pred: (n: HostNode) => boolean): Hit[] {
  const out: Hit[] = []
  walk(tree, (node, anc) => { if (pred(node)) out.push({ node, anc }) })
  return out
}

export const find = (tree: unknown, pred: (n: HostNode) => boolean): Hit | null => findAll(tree, pred)[0] ?? null

/** The value, or fail the test when it is null or undefined. */
export function must<T>(v: T | null | undefined, what = 'value'): T {
  if (v === null || v === undefined) throw new Error(`${what} missing`)
  return v
}

/** Like `find`, but a missing node fails the test with `what`. */
export function get(tree: unknown, pred: (n: HostNode) => boolean, what = 'node'): HostNode {
  const hit = find(tree, pred)
  if (hit === null) throw new Error(`${what} not found`)
  return hit.node
}

export function text(node: unknown): string {
  if (node === null || node === undefined || typeof node === 'boolean') return ''
  if (Array.isArray(node)) return node.map(text).join(' ')
  if (!isHost(node)) return String(node)
  return text(node.props['children'])
}

export const normText = (node: unknown): string => text(node).replace(/\s+/g, ' ').trim()

/** A node's DOM `textContent` (siblings concatenated as a browser renders them, unlike `text`). */
export function textContent(node: unknown): string {
  if (node === null || node === undefined || typeof node === 'boolean') return ''
  if (Array.isArray(node)) return node.map(textContent).join('')
  if (!isHost(node)) return String(node)
  return textContent(node.props['children'])
}

/** First class token of a node's className. */
export const cls = (n: HostNode): string => String(n.props['className'] ?? '')
export const hasCls = (name: string) => (n: HostNode): boolean => cls(n).split(' ').includes(name)
export const byCls = (name: string) => (n: HostNode): boolean => n.props['className'] === name
export const byAttr = (k: string, v: unknown) => (n: HostNode): boolean => n.props[k] === v

// --- events -------------------------------------------------------------------------------------

export interface FakeEvent {
  key?: string
  stopped: boolean
  prevented: boolean
  stopPropagation(): void
  preventDefault(): void
}

export function makeEvent(key?: string): FakeEvent {
  const ev: FakeEvent = {
    stopped: false,
    prevented: false,
    stopPropagation() { ev.stopped = true },
    preventDefault() { ev.prevented = true },
  }
  if (key !== undefined) ev.key = key
  return ev
}

function call(node: HostNode, handler: string, ev: FakeEvent): unknown {
  const fn = node.props[handler]
  return typeof fn === 'function' ? (fn as (e: FakeEvent) => unknown)(ev) : undefined
}

/** Click `hit` and bubble to its ancestors until a handler stops propagation. */
export function fire(hit: Hit | null): { stopped: boolean; prevented: boolean; results: unknown[] } {
  if (hit === null) throw new Error('click target not found')
  const ev = makeEvent()
  const results = [call(hit.node, 'onClick', ev)]
  for (const a of [...hit.anc].reverse()) {
    if (ev.stopped) break
    results.push(call(a, 'onClick', ev))
  }
  return { stopped: ev.stopped, prevented: ev.prevented, results }
}

export function keydown(node: HostNode, key: string): { stopped: boolean; prevented: boolean } {
  const ev = makeEvent(key)
  call(node, 'onKeyDown', ev)
  return { stopped: ev.stopped, prevented: ev.prevented }
}

export const tick = (): Promise<void> => new Promise(r => setTimeout(r, 0))

export function deferred<T>(): { promise: Promise<T>; resolve: (v: T) => void; reject: (e: unknown) => void } {
  let resolve: (v: T) => void = () => undefined
  let reject: (e: unknown) => void = () => undefined
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

/** Hand every `ref` a fake element whose `focus()` logs its accessible name. */
export function attachRefs(tree: unknown, focusLog: string[]): void {
  walk(tree, n => {
    const ref = n.props['ref']
    if (ref === undefined || ref === null) return
    const name = n.props['role'] === 'dialog' ? 'dialog' : String(n.props['id'] ?? n.props['aria-label'] ?? text(n).trim())
    const el = { tag: n.type, name, disabled: n.props['disabled'] === true, focus: () => { focusLog.push(name) }, scrollIntoView: () => undefined }
    if (typeof ref === 'function') ref(el)
    else (ref as { current: unknown }).current = el
  })
}

// --- mounting -----------------------------------------------------------------------------------

export interface Storage {
  readonly data: Record<string, unknown>
  get<T>(k: string, fallback: T): T
  set(k: string, v: unknown): void
}

export function makeStorage(init: Record<string, unknown> = {}): Storage {
  const data = { ...init }
  return { data, get: <T>(k: string, fb: T) => (Object.hasOwn(data, k) ? data[k] as T : fb), set: (k, v) => { data[k] = v } }
}

export interface RestCall { readonly path: string; readonly opts: PluginRestOptions | null }
export type RestHandler = (path: string, opts?: PluginRestOptions) => unknown

export interface Mounted {
  readonly rests: RestCall[]
  readonly focusLog: string[]
  readonly client: FakeQueryClient
  /** Invocations per component name across this mount's renders. */
  readonly renderCounts: ReadonlyMap<string, number>
  render(): unknown
  /** Re-render only components whose state changed (and their subtrees), like a React state update. */
  renderDirty(): unknown
  /** Unmount: run every effect cleanup (intervals, subscriptions) and drop all hook state. */
  unmount(): void
  posts(): RestCall[]
}

export interface MountOptions {
  focused?: string | null
  storage?: Storage
  rest?: RestHandler
  /** Extra or overriding `ctx` members (`os`, `registerSettingsPage: undefined` for older hosts, ...). */
  ctx?: Record<string, unknown>
}

function makeCtx(rests: RestCall[], regs: PluginContribution[], opts: MountOptions): PluginContext {
  const rest = opts.rest ?? (() => ({ cards: [] }))
  const ctx = {
    source: 'test',
    rest: async (path: string, o?: PluginRestOptions) => {
      rests.push({ path, opts: o === undefined ? null : structuredClone(o) })
      return rest(path, o)
    },
    onDispose: () => undefined,
    register: () => () => undefined,
    registerMany: (items: PluginContribution[]) => { regs.push(...items); return () => undefined },
    registerSettingsPage: (page: PluginContribution) => { regs.push(page); return () => undefined },
    storage: opts.storage ?? makeStorage(),
    ...opts.ctx,
  }
  return ctx as unknown as PluginContext
}

/** Register the plugin against a fake ctx; the settings page lands in `regs` with id `settings`. */
export function registerPlugin(opts: MountOptions = {}): { regs: PluginContribution[]; rests: RestCall[] } {
  env.focused = opts.focused ?? null
  env.notifications.length = 0
  const rests: RestCall[] = []
  const regs: PluginContribution[] = []
  plugin.register(makeCtx(rests, regs, opts))
  return { regs, rests }
}

/** Mount one registered area (`pane`, `page`, `settings`, `status-pill`) with fresh hooks and client. */
export function mountArea(id: string, opts: MountOptions = {}): Mounted {
  const { regs, rests } = registerPlugin(opts)
  const area = regs.find(r => r.id === id)
  if (area?.render === undefined) throw new Error(`${id} not registered`)
  const areaRender = area.render
  const hooks = new Hooks()
  // Runs after the current test, or at the end of the describe / file that mounted it.
  afterAll(() => { hooks.unmount() })
  const client = makeClient()
  const focusLog: string[] = []
  const pass = (dirtyOnly: boolean) => {
    env.hooks = hooks
    env.client = client
    env.queries.length = 0
    dirtyPass = dirtyOnly ? new Set(hooks.dirty) : null
    hooks.dirty.clear()
    let tree: unknown
    try { tree = expand(areaRender()) } finally { dirtyPass = null }
    hooks.gc()
    attachRefs(tree, focusLog)
    hooks.flush()
    return tree
  }
  const posts = () => rests.filter(r => r.opts?.method === 'POST')
  return { rests, focusLog, client, renderCounts: hooks.renderCounts, render: () => pass(false), renderDirty: () => pass(true), unmount: () => hooks.unmount(), posts }
}

/** Register the plugin and mount its right-sidebar pane with fresh hooks, queries and client. */
export const mountPane = (opts: MountOptions = {}): Mounted => mountArea('pane', opts)

const activeTab = (tree: unknown): unknown => find(tree, byAttr('role', 'tabpanel'))?.node.props['data-tab'] ?? null

function withLocation<T>(hash: string, fn: () => T): T {
  const prev = Object.getOwnPropertyDescriptor(globalThis, 'location')
  Object.defineProperty(globalThis, 'location', { value: { hash, search: '' }, configurable: true, writable: true })
  try {
    return fn()
  } finally {
    if (prev === undefined) Reflect.deleteProperty(globalThis, 'location')
    else Object.defineProperty(globalThis, 'location', prev)
  }
}

/** Mount the `/factonio` page routed to `tab`; a routed tab applies in an effect, so render twice if needed. */
export function mountPage(tab: string, opts: MountOptions = {}): Mounted {
  const m = mountArea('page', opts)
  const render = () => withLocation(`#/factonio?tab=${tab}`, () => {
    const tree = m.render()
    return activeTab(tree) === tab ? tree : m.render()
  })
  return { ...m, render }
}

// --- sidebar navigation -------------------------------------------------------------------------

export const DISCLOSURES = ['toggle-ws', 'toggle-unit', 'toggle-history']
const isCollapsedDisclosure = (n: HostNode) => DISCLOSURES.includes(String(n.props['data-action'])) && n.props['aria-expanded'] === 'false'
const isHistoryCard = (n: HostNode) => n.props['data-action'] === 'open-history-card'

/** A rendered card: a full card (`article`) or a compact round-history row. */
export const isCardNode = (n: HostNode): boolean => n.type === 'article' || n.props['className'] === 'fc-sb-hrow'

/**
 * Open every collapsed workstream, framing strip, delivery unit and round history; with `cards`,
 * also expand each compact history row into its full card.
 */
export function expandDisclosures(m: Mounted, tree: unknown, { cards = false } = {}): unknown {
  const pred = (n: HostNode) => isCollapsedDisclosure(n) || (cards && isHistoryCard(n))
  for (let i = 0; i < 200; i++) {
    const hit = find(tree, pred)
    if (hit === null) return tree
    fire(hit)
    tree = m.render()
  }
  throw new Error('expandDisclosures did not settle')
}

const isUnit = byCls('fc-sb-unit')

/** A delivery unit by key (first match) or by its index in render order (keys repeat across workstreams). */
export function unitNode(tree: unknown, key: string | number): Hit | null {
  if (typeof key === 'number') return findAll(tree, isUnit)[key] ?? null
  return find(tree, n => isUnit(n) && n.props['data-unit'] === key)
}

export const unitByKey = (tree: unknown, key: string): HostNode => {
  const hit = unitNode(tree, key)
  if (hit === null) throw new Error(`unit ${key} not found`)
  return hit.node
}

function stageTrigger(unit: HostNode, stage: string): Hit | null {
  if (stage !== 'history') return find(unit, n => n.props['data-action'] === 'select-stage' && n.props['data-stage'] === stage)
  return find(unit, byAttr('data-action', 'select-retry'))
    ?? find(unit, byAttr('data-action', 'open-history'))
    ?? find(unit, n => n.props['data-action'] === 'select-stage' && n.props['aria-pressed'] === 'false')
}

/** Select one spine stage of a unit (`history` via the Retry chip or `Full log`); a no-op when selected. */
export function selectStage(m: Mounted, tree: unknown, key: string | number, stage: string): unknown {
  for (let i = 0; i < 3; i++) {
    const unit = unitNode(tree, key)
    if (unit === null) return tree
    if (find(unit.node, byCls('fc-sb-detail'))?.node.props['data-stage'] === stage) return tree
    const hit = stageTrigger(unit.node, stage)
    if (hit === null) return tree
    fire(hit)
    tree = m.render()
  }
  return tree
}

const STAGE_ORDER = ['build', 'checks', 'code', 'behavior', 'gate', 'history']
const hasCard = (tree: unknown, id: string) => find(tree, n => isCardNode(n) && n.props['data-id'] === id) !== null

function stagesUntilCard(m: Mounted, tree: unknown, unit: number, id: string): unknown {
  for (const stage of STAGE_ORDER) {
    tree = expandDisclosures(m, selectStage(m, tree, unit, stage))
    if (hasCard(tree, id)) return tree
  }
  return tree
}

/** Reveal a card: open every disclosure, try each unit's stages until it renders, expand its history row. */
export function revealCard(m: Mounted, tree: unknown, id: string): unknown {
  tree = expandDisclosures(m, tree)
  const count = findAll(tree, isUnit).length
  for (let u = 0; u < count && !hasCard(tree, id); u++) tree = stagesUntilCard(m, tree, u, id)
  const row = find(tree, n => n.props['className'] === 'fc-sb-hrow' && n.props['data-id'] === id)
  if (row === null) return tree
  fire(find(row.node, isHistoryCard))
  return m.render()
}

/** Open a card's drawer, revealing the card first; a no-op when the drawer is open. */
export function openDrawer(m: Mounted, tree: unknown, id: string): unknown {
  tree = revealCard(m, tree, id)
  const art = find(tree, n => n.type === 'article' && n.props['data-id'] === id)
  if (art === null || art.node.props['data-open'] === 'true') return tree
  fire(find(art.node, byAttr('data-action', 'toggle-card')))
  return m.render()
}
