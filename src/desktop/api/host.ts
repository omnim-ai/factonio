import type { Host, HostComposer, PluginContext, ReadableAtom } from '@hermes/plugin-sdk'
import { canonicalParam, safeHttpsUrl } from '../pure/formatters'
import { PANE_ID, ROUTE_PATH } from '../pure/constants'
import { host, useEffect, useMemo, useRef, useState } from './runtime'

const NO_FOCUSED_SESSION: ReadableAtom<string | null> = { get: () => null, subscribe: () => () => undefined }

// The focused stored session atom; an older or minimal host without `host.state` reads as unfocused.
export const focusedSessionAtom = (): ReadableAtom<string | null> => host.state?.focusedStoredSessionId ?? NO_FOCUSED_SESSION

/** The connection and profile a `ctx.rest` call made now reaches (the focused agent's, else the window's own), as one
 * comparable key; null on a host that does not say. */
export function requestScope(): string | null {
  const { focusedSessionOwner, connectionId, gatewayProfile } = hostState()
  const owner = focusedSessionOwner?.get()
  const profile = owner?.profile || gatewayProfile?.get()
  return profile ? JSON.stringify([owner?.connectionId || connectionId?.get() || '', profile]) : null
}

const hostState = (): Partial<Host['state']> => host.state ?? {}

/** Called whenever anything `requestScope` reads may have changed. */
export function onRequestScope(listener: () => void): () => void {
  const { focusedSessionOwner, connectionId, gatewayProfile } = hostState()
  const stops = [focusedSessionOwner, connectionId, gatewayProfile].map(atom => atom?.subscribe(listener))
  return () => { for (const stop of stops) stop?.() }
}

const currentRoute = (): string => {
  try {
    const loc = globalThis.location
    return `${String(loc?.search ?? '')}${String(loc?.hash ?? '')}`
  } catch { return '' }
}

type RouteListener = (value: string) => void

/**
 * The page route as a host-compatible atom (`useValue(ROUTE)` re-renders on a route change). The host's
 * `useValue` is nanostores' `useStore`, which reads `value` and calls `listen`, so both are served.
 * shortcut: only `hashchange` / `popstate` are seen; a host `history.pushState` to another `/factonio` query
 * stays invisible until the SDK serves a route atom of its own.
 */
export const ROUTE: ReadableAtom<string> & { readonly value: string; listen(listener: RouteListener): () => void } = {
  get: currentRoute,
  get value() { return currentRoute() },
  listen(listener) {
    const target = globalThis as { addEventListener?: unknown; removeEventListener?: unknown }
    if (typeof target.addEventListener !== 'function' || typeof target.removeEventListener !== 'function') return () => undefined
    const on = () => listener(currentRoute())
    globalThis.addEventListener('hashchange', on)
    globalThis.addEventListener('popstate', on)
    return () => {
      globalThis.removeEventListener('hashchange', on)
      globalThis.removeEventListener('popstate', on)
    }
  },
  subscribe(listener) {
    listener(currentRoute())
    return ROUTE.listen(listener)
  },
}

/** `onRoute` on each route change `ROUTE` sees, `onEntry` on each one of the history entry the browser reports (the
 * Navigation API). */
function listenNavigation(onRoute: () => void, onEntry: () => void): () => void {
  const { navigation } = globalThis as { navigation?: EventTarget }
  const stop = ROUTE.listen(onRoute)
  navigation?.addEventListener('currententrychange', onEntry)
  return () => {
    stop()
    navigation?.removeEventListener('currententrychange', onEntry)
  }
}

/** Called on any navigation inside this page: Back, Forward, a hash change and, where the browser reports it (the
 * Navigation API), a `history.pushState` to another URL. */
export function onNavigate(listener: () => void): () => void {
  const from = globalThis.location?.href
  const onEntry = () => { if (globalThis.location?.href !== from) listener() }
  return listenNavigation(listener, onEntry)
}

type HistoryEntry = { readonly id: string; readonly key: string }
type Navigation = EventTarget & { readonly currentEntry?: HistoryEntry | null }

/** This page's history entry: `key` is its place in the history, `id` also changes when a link to the same address replaces it.
 * Null where the browser does not say (the Navigation API); there every move counts as a link. */
export const historyEntry = (): HistoryEntry | null => (globalThis as { navigation?: Navigation }).navigation?.currentEntry ?? null

const visitId = (): string => historyEntry()?.id ?? currentRoute()

/** `historyEntry().id` as an atom like `ROUTE`, which a link to the same address leaves unchanged; the route itself where the
 * browser does not say. */
export const VISIT: typeof ROUTE = {
  get: visitId,
  get value() { return visitId() },
  listen(listener) {
    const on = () => listener(visitId())
    return listenNavigation(on, on)
  },
  subscribe(listener) {
    listener(visitId())
    return VISIT.listen(listener)
  },
}

// `?workstream=` from the hash route (`#/factonio?workstream=…`) or the plain search string; a deep link
// naming only the historical `legacy` key (`?tenant=`) still resolves.
export function routeQueryParam(name: string, legacy: string = name) {
  try {
    const loc = globalThis.location
    const hash = String(loc?.hash || '')
    const q = hash.includes('?') ? hash.slice(hash.indexOf('?') + 1) : String(loc?.search || '').replace(/^\?/, '')
    return canonicalParam(new URLSearchParams(q), name, legacy)
  } catch {
    return null
  }
}

// Factonio right-sidebar tab (docked in the Files tab strip); older hosts open the page instead.
export function revealSidebar() {
  if (typeof host.revealPane === 'function') host.revealPane(PANE_ID)
  else host.navigate(ROUTE_PATH)
}

/** The sidebar's scope: the focused chat, or every chat. */
export const RAIL_SCOPES = ['session', 'global'] as const
export type RailScope = (typeof RAIL_SCOPES)[number]

/** A pending "reveal this item in the sidebar" request (`ctx.storage` key `rail.focus`), consumed once by the rail. */
export interface RailFocus { readonly itemId: string; readonly scope: RailScope; readonly at: number }
export const RAIL_FOCUS_KEY = 'rail.focus'

const railFocusListeners = new Set<() => void>()

function isRailFocus(v: unknown): v is RailFocus {
  if (typeof v !== 'object' || v === null) return false
  const { itemId, scope, at } = v as Record<string, unknown>
  return typeof itemId === 'string' && itemId.trim() !== '' && RAIL_SCOPES.includes(scope as RailScope) && typeof at === 'number' && Number.isFinite(at)
}

/** The stored focus request, or null when absent or malformed. */
export function readRailFocus(ctx: PluginContext): RailFocus | null {
  try {
    const v: unknown = typeof ctx?.storage?.get === 'function' ? ctx.storage.get<unknown>(RAIL_FOCUS_KEY, null) : null
    return isRailFocus(v) ? { itemId: v.itemId, scope: v.scope, at: v.at } : null
  } catch { return null }
}

export function clearRailFocus(ctx: PluginContext): void {
  try {
    if (typeof ctx?.storage?.set === 'function') ctx.storage.set(RAIL_FOCUS_KEY, null)
  } catch { /* storage is best-effort */ }
}

/** Called whenever `revealItem` stores a new request (a mounted rail reads it at once). */
export function onRailFocus(listener: () => void): () => void {
  railFocusListeners.add(listener)
  return () => { railFocusListeners.delete(listener) }
}

/**
 * Reveal one inbox item in the Factonio sidebar: store `{itemId, scope, at}` under `rail.focus`, then reveal the
 * pane; the rail switches scope, scrolls the item into view and focuses its first action. A host that cannot
 * reveal panes opens the item on the page instead.
 */
export function revealItem(ctx: PluginContext, itemId: string, scope: RailScope): 'revealed' | 'navigated' {
  if (typeof host.revealPane !== 'function') {
    host.navigate(`${ROUTE_PATH}?${new URLSearchParams({ tab: 'work', item: itemId }).toString()}`)
    return 'navigated'
  }
  try {
    if (typeof ctx?.storage?.set === 'function') ctx.storage.set(RAIL_FOCUS_KEY, { itemId, scope, at: Date.now() })
  } catch { /* storage is best-effort */ }
  for (const listener of [...railFocusListeners]) listener()
  host.revealPane(PANE_ID)
  return 'revealed'
}

const reviewLinkListeners = new Set<(href: string) => void>()
/** A link to a Unit's `Specialist reviews` was followed: a page already on that route sees no navigation. */
export const reviewLinkFollowed = (href: string): void => { for (const listener of [...reviewLinkListeners]) listener(href) }
/** Counts the followed links to exactly `href`, so a section already on show takes the focus again. */
export function useReviewLink(href: string): number {
  const [followed, setFollowed] = useState(0)
  useEffect(() => {
    const listener = (to: string) => { if (to === href) setFollowed(n => n + 1) }
    reviewLinkListeners.add(listener)
    return () => { reviewLinkListeners.delete(listener) }
  }, [href])
  return followed
}

type Revealable = { focus?: () => void; scrollIntoView?: (o?: ScrollIntoViewOptions) => void }

/** One deliberate request to go somewhere, as a reveal trigger: it is honoured once, so an element that mounts again
 * later (a moved row, a reopened group) never takes the focus for it. `block`: where it lands in view. */
export interface Go { readonly block?: ScrollLogicalPosition }
const spentGoes = new WeakSet<object>()
/** Drop a request nothing on show took, so it never moves the focus later. */
export const spendGo = (go: object): void => { spentGoes.add(go) }

/** Where `on` lands in view; null for a `Go` already honoured, which this call spends. */
const landing = (on: unknown): ScrollLogicalPosition | null => {
  if (typeof on !== 'object' || on === null) return 'nearest'
  if (spentGoes.has(on)) return null
  spentGoes.add(on)
  return (on as Go).block ?? 'nearest'
}

const reveal = (el: Revealable | null, on: unknown, focus: boolean) => {
  const block = on && el !== null ? landing(on) : null
  if (block === null) return
  try {
    el?.scrollIntoView?.({ block })
    if (focus) el?.focus?.()
  } catch { /* focus is best-effort */ }
}

/** A ref whose element scrolls into view, and takes focus unless `focus` is false, each time `trigger` (or `also`)
 * changes to a truthy value (a `Go` object: once ever). */
export function useRevealWhen<T extends Revealable>(trigger: unknown, { also, focus = true }: { also?: unknown; focus?: boolean } = {}) {
  const ref = useRef<T | null>(null)
  useEffect(() => { reveal(ref.current, trigger, focus) }, [trigger, focus])
  useEffect(() => { reveal(ref.current, also, focus) }, [also, focus])
  return ref
}

/** `useRevealWhen` that also takes focus. */
export const useFocusWhen = <T extends Revealable>(trigger: unknown, also?: unknown) => useRevealWhen<T>(trigger, { also })

/**
 * A callback ref that publishes its element's rendered height (`offsetHeight`) as the CSS property `name` on the
 * enclosing `.fc2-rail`, kept current while it resizes and removed when it goes, so the rail's scroll margins follow
 * its real wrapped size instead of constants.
 */
export function usePinnedHeight(name: string) {
  const stop = useRef<(() => void) | null>(null)
  return useMemo(() => (el: HTMLElement | null) => {
    stop.current?.()
    stop.current = null
    if (typeof el?.closest !== 'function' || typeof ResizeObserver !== 'function') return
    // Resolved on every publish: a renderer may hand over the element before attaching it to the rail.
    let rail: HTMLElement | null = null
    const publish = () => {
      rail = el.closest<HTMLElement>('.fc2-rail') ?? rail
      rail?.style.setProperty(name, `${el.offsetHeight}px`)
    }
    const watch = new ResizeObserver(publish)
    watch.observe(el)
    publish()
    stop.current = () => {
      watch.disconnect()
      rail?.style.removeProperty(name)
    }
  }, [name])
}

// Only a barrier-clean `https:` URL (`safeHttpsUrl`) is ever opened; anything else is dropped silently.
export function openExternalUrl(ctx: PluginContext, raw: string) {
  const url = safeHttpsUrl(raw)
  if (url === null) return
  const fallback = () => {
    try { globalThis.window?.open?.(url, '_blank', 'noopener,noreferrer') } catch { /* ignore */ }
  }
  if (typeof ctx?.os?.openExternal === 'function') {
    Promise.resolve()
      .then(() => ctx.os.openExternal(url))
      .then(ok => { if (ok === false) fallback() }, fallback)
  } else {
    fallback()
  }
}

// ctx.os clipboard door (feature-detected); a throw or an explicit `false` means not copied.
async function writeOsClipboard(ctx: PluginContext, text: string) {
  try {
    return typeof ctx?.os?.writeClipboard === 'function' ? (await ctx.os.writeClipboard(text)) !== false : false
  } catch { return false }
}

async function writeNavigatorClipboard(text: string) {
  try {
    const clip = globalThis.navigator?.clipboard
    if (typeof clip?.writeText === 'function') {
      await clip.writeText(text)
      return true
    }
  } catch { /* not copied */ }
  return false
}

export async function copyText(ctx: PluginContext, text: string, what: string) {
  const ok = (await writeOsClipboard(ctx, text)) || (await writeNavigatorClipboard(text))
  host.notify(ok ? { kind: 'info', message: `Copied ${what}` } : { kind: 'error', message: `Failed to copy ${what}` })
  return ok
}

type MaybeComposer = Partial<HostComposer> | null | undefined

// insertText first, then setDraft; a throw from either leaves the prompt unplaced.
async function placeInComposer(composer: MaybeComposer, text: string) {
  let placed = false
  try {
    if (typeof composer?.insertText === 'function') placed = (await composer.insertText(null, text, { mode: 'block' })) === true
    if (!placed && typeof composer?.setDraft === 'function') placed = (await composer.setDraft(null, text)) === true
  } catch { placed = false }
  return placed
}

function focusComposer(composer: MaybeComposer) {
  try { if (typeof composer?.focus === 'function') composer.focus(null) } catch { /* focus is best-effort */ }
}

async function prefillComposer(composer: MaybeComposer, text: string) {
  if (!(await placeInComposer(composer, text))) return false
  focusComposer(composer)
  return true
}

const hasComposerPrefill = (composer: MaybeComposer) => typeof composer?.insertText === 'function' || typeof composer?.setDraft === 'function'

// Clipboard fallback for the reply prompt: ctx.os first, then navigator; any throw means not copied.
async function copyReplyPrompt(ctx: PluginContext, text: string) {
  try {
    let copied = typeof ctx?.os?.writeClipboard === 'function' ? (await ctx.os.writeClipboard(text)) !== false : false
    if (!copied && typeof globalThis.navigator?.clipboard?.writeText === 'function') {
      await globalThis.navigator.clipboard.writeText(text)
      copied = true
    }
    return copied
  } catch { return false }
}

export type ReplyPlacement = 'composer' | 'clipboard' | 'failed'

/** Prefill + focus the active composer with `text` (never submits), else copy it to the clipboard. */
export async function prefillReply(ctx: PluginContext, text: string): Promise<ReplyPlacement> {
  if (await prefillComposer(host.composer, text)) return 'composer'
  return (await copyReplyPrompt(ctx, text)) ? 'clipboard' : 'failed'
}

export type MarkStepDoneResult = 'composer' | 'clipboard' | 'submitted' | 'failed'

// `::your-turn` Mark Done: on hosts with a draft API, prefill + focus the composer (never sends) like
// prefillReply, copying to the clipboard when no composer is open; direct submit only on older hosts.
export async function markStepDone(text: string, sessionId: string | null | undefined): Promise<MarkStepDoneResult> {
  const composer: MaybeComposer = host.composer
  if (hasComposerPrefill(composer)) {
    if (await prefillComposer(composer, text)) return 'composer'
    const copied = await writeNavigatorClipboard(text)
    host.notify(copied
      ? { kind: 'info', message: 'No chat composer is open; copied the reply. Paste it into the thread.' }
      : { kind: 'error', message: 'No chat composer is open and the reply could not be copied.' })
    return copied ? 'clipboard' : 'failed'
  }
  try {
    if (typeof composer?.submit === 'function' && composer.submit(sessionId ?? null, text) !== false) return 'submitted'
  } catch { /* fall through to the error notice */ }
  host.notify({ kind: 'error', message: 'Could not send the reply to the chat.' })
  return 'failed'
}

const isAllowedChoice = (v: unknown, allowed: readonly string[]): v is string => typeof v === 'string' && allowed.includes(v)

// Scope + filters persist through the curated ctx.storage door (feature-detected).
export function usePersistedChoice<F extends string | null>(ctx: PluginContext, key: string, allowed: readonly string[], fallback: F) {
  const storage = ctx?.storage
  const [value, setValue] = useState<string | F>(() => {
    let v: unknown = fallback
    try {
      if (typeof storage?.get === 'function') v = storage.get<unknown>(key, fallback)
    } catch {
      v = fallback
    }
    if (v === fallback) return fallback
    return isAllowedChoice(v, allowed) ? v : fallback
  })
  const update = (next: string) => {
    setValue(next)
    try {
      if (typeof storage?.set === 'function') storage.set(key, next)
    } catch { /* storage is best-effort */ }
  }
  return [value, update] as const
}

/** The stored id list under `key`: non-blank strings only, the `cap` most recent; anything else reads as empty. */
function readIds(storage: PluginContext['storage'] | undefined, key: string, cap: number): readonly string[] {
  try {
    const v: unknown = typeof storage?.get === 'function' ? storage.get<unknown>(key, []) : []
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string' && x.trim() !== '').slice(-cap) : []
  } catch { return [] }
}

/** A set of ids persisted through the same ctx.storage door (the `cap` most recently opened kept), read at mount.
 * Each change applies to the latest set, so two changes before the next render both land. */
export function usePersistedSet(ctx: PluginContext, key: string, cap: number) {
  const storage = ctx?.storage
  const [ids, setIds] = useState<readonly string[]>(() => readIds(storage, key, cap))
  const latestRef = useRef(ids)
  const toggle = (id: string) => {
    const cur = latestRef.current
    const next = cur.includes(id) ? cur.filter(x => x !== id) : [...cur, id].slice(-cap)
    latestRef.current = next
    setIds(next)
    try {
      if (typeof storage?.set === 'function') storage.set(key, next)
    } catch { /* storage is best-effort */ }
  }
  const add = (id: string) => { if (!latestRef.current.includes(id)) toggle(id) }
  return { has: (id: string) => ids.includes(id), toggle, add }
}

/** One manual open/closed choice. */
interface DisclosureEntry { readonly id: string; readonly open: boolean }

const isDisclosureEntry = (e: unknown): e is DisclosureEntry => {
  const r = e as Partial<DisclosureEntry> | null
  return typeof r === 'object' && r !== null && typeof r.id === 'string' && r.id.trim() !== '' && typeof r.open === 'boolean'
}

/** The stored entries under `key`: well-formed ones only, one per id, the `cap` most recent. */
function readDisclosures(storage: PluginContext['storage'] | undefined, key: string, cap: number): readonly DisclosureEntry[] {
  try {
    const v: unknown = typeof storage?.get === 'function' ? storage.get<unknown>(key, []) : []
    if (!Array.isArray(v)) return []
    const valid = v.filter(isDisclosureEntry)
    return valid.filter((e, i) => valid.findIndex(x => x.id === e.id) === i).map(({ id, open }) => ({ id, open })).slice(-cap)
  } catch { return [] }
}

/** The manual open/closed choices of `useDisclosure`, by identity. */
export interface Disclosure {
  /** The choice made for `id`, else `fallback`. */
  isOpen(id: string, fallback: boolean): boolean
  set(id: string, open: boolean): void
}

/**
 * Manual open/closed choices persisted through ctx.storage under `key` as `{id, open}` and read at mount, so they
 * survive a remount and a chat switch. A choice belongs to its item alone: no served status, activity or revision
 * ever opens, closes or forgets it. `cap` bounds the store (the most recent choices kept).
 */
export function useDisclosure(ctx: PluginContext, key: string, cap: number): Disclosure {
  const storage = ctx?.storage
  const [entries, setEntries] = useState<readonly DisclosureEntry[]>(() => readDisclosures(storage, key, cap))
  const latestRef = useRef(entries)
  return {
    isOpen: (id, fallback) => entries.find(e => e.id === id)?.open ?? fallback,
    set(id, open) {
      const next = [...latestRef.current.filter(e => e.id !== id), { id, open }].slice(-cap)
      latestRef.current = next
      setEntries(next)
      try {
        if (typeof storage?.set === 'function') storage.set(key, next)
      } catch { /* storage is best-effort */ }
    },
  }
}
