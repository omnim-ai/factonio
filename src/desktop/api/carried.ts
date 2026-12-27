// What the owner opened or typed in a sidebar control, kept in memory under the control's exact terms. A refresh that moves the
// control mounts it anew in another place, in the render that removes the old one: the new one starts from what the old one
// had, and a change made by either reaches whichever is mounted. It goes with its last control, except typed text (a draft)
// while an inbox read still offers its very terms: a fold, another question or a failed post never lose it. On the page the
// same holds between its own controls, apart from the sidebar's, for as long as `Work` is on show (`useKeptForms`); there two
// controls on show at once keep their own text, and one that is gone (its request ended since) speaks for what took its place.
import type { ActionV2, InboxItemV2 } from '../types/api.generated'
import { actionId } from './actionOffer'
import { boundedSet, getOrCreate } from './registry'
import { useEffect, useState } from './runtime'
import { scopeOf } from './scope'

/** The most entries kept: past it, the oldest goes. */
const KEPT = 64
const DRAFT = 'edits'
type Terms = Pick<ActionV2, 'kind' | 'method' | 'endpoint' | 'pins' | 'consequence_label'>

/** Names a `part` of the control of `action` under its exact terms. */
export const termsKey = (action: Terms, part: string): string => JSON.stringify([actionId(action), action.consequence_label, part])

type Copy = (value: never) => void
type Next<T> = T | ((prev: T) => T)
interface Kept { value: unknown; readonly copies: Set<Copy> }

const isBlank = (draft: unknown): boolean => draft === null || Object.values(draft as Readonly<Record<string, string>>).every(v => v === '')
const PAGE = 'page '
/** `key` for a control on the page: never shared with the sidebar's copy. */
export const onPage = (key: string): string => `${PAGE}${key}`
/** Whether a page control left something to come back to: an open form, or typed text. */
const isInUse = (key: string, value: unknown): boolean => (key.endsWith(`,"${DRAFT}"]`) ? !isBlank(value) : value !== null && value !== false && value !== '')

class Carried {
  private readonly kept = new Map<string, Kept>()
  /** The drafts each inbox (by chat scope) offers the terms of, as last read. */
  private readonly asked = new Map<string, Set<string>>()
  /** How many views keep page forms whose control is off show. */
  private keepers = 0
  /** When each copy was first shown and last taken away, in steps of `clock`. */
  private readonly shown = new WeakMap<Copy, number>()
  private readonly gone = new WeakMap<Copy, number>()
  private clock = 0

  /** What a new control starts from; one on the page only where page forms are kept. */
  start(key: string): Kept | undefined { return key.startsWith(PAGE) && this.keepers === 0 ? undefined : this.kept.get(key) }

  /** `copy` is mounted with `value`; the answer lets go of it. */
  hold(key: string, value: unknown, copy: Copy): () => void {
    const entry = getOrCreate(this.kept, key, () => ({ value, copies: new Set<Copy>() }))
    entry.value = value
    entry.copies.add(copy)
    if (!this.shown.has(copy)) this.shown.set(copy, ++this.clock)
    return () => {
      entry.copies.delete(copy)
      this.gone.set(copy, ++this.clock)
      if (entry.copies.size > 0) return
      const asked = [...this.asked.values()].some(keys => keys.has(key)) && !isBlank(entry.value)
      if (asked || (this.keepers > 0 && key.startsWith(PAGE) && isInUse(key, entry.value))) boundedSet(this.kept, key, entry, KEPT)
      else this.kept.delete(key)
    }
  }

  /** `next` (a value, or what makes it from the kept one) set by the copy `by`; the answer is the value. It is at once in every
   * mounted copy; on the page `by` alone has it while shown, and once gone the copies shown since, each from its own value. */
  put<T>(key: string, next: Next<T>, by?: Copy): Next<T> {
    const entry = this.kept.get(key)
    if (entry === undefined) return next
    const to = typeof next === 'function' ? (next as (prev: T) => T)(entry.value as T) : next
    const isPage = key.startsWith(PAGE)
    const heirs = isPage ? this.heirsOf(entry, by) : [...entry.copies]
    if (heirs === null) return to
    entry.value = to
    for (const copy of heirs) copy((isPage ? next : to) as never)
    if (entry.copies.size === 0 && isBlank(to)) this.kept.delete(key)
    return to
  }

  /** The page's copies that took the place of `by`: none while it is on show. Null: only others are, and theirs is their own. */
  private heirsOf({ copies }: Kept, by: Copy | undefined): Copy[] | null {
    const left = by === undefined || copies.has(by) ? undefined : this.gone.get(by)
    if (left === undefined) return []
    const heirs = [...copies].filter(copy => (this.shown.get(copy) ?? 0) > left)
    return heirs.length === 0 && copies.size > 0 ? null : heirs
  }

  /** Nothing of the page form `terms` starts names is there for a later control; what is on show is its sender's to close. */
  spend(terms: string): void {
    for (const [key, entry] of [...this.kept]) {
      if (!key.startsWith(terms)) continue
      entry.value = null
      if (entry.copies.size === 0) this.kept.delete(key)
    }
  }

  /** Keep page forms while the caller is on show; the answer lets the ones off show go. */
  keepPage(): () => void {
    this.keepers += 1
    return () => {
      this.keepers -= 1
      if (this.keepers > 0) return
      for (const [key, entry] of [...this.kept]) if (key.startsWith(PAGE) && entry.copies.size === 0) this.kept.delete(key)
    }
  }

  /** What `scope`'s inbox offers now; a draft whose terms it no longer does is forgotten, unless its form is on show. */
  ask(scope: string, now: Set<string>): void {
    const gone = [...this.asked.get(scope) ?? []].filter(key => !now.has(key))
    this.asked.set(scope, now)
    for (const key of gone) {
      for (const keys of this.asked.values()) keys.delete(key)
      if (this.kept.get(key)?.copies.size === 0) this.kept.delete(key)
    }
  }
}

const stores = new WeakMap<object, Carried>()
const storeOf = (scope: object): Carried => getOrCreate(stores, scope, () => new Carried())

/** `useState`, starting from what is kept under `key` (null: nothing ever is). */
export function useCarried<T extends string | boolean | object | null>(ctx: object, key: string | null, init: T) {
  const store = storeOf(scopeOf(ctx))
  const [value, setValue] = useState<T>(() => {
    const entry = key === null ? undefined : store.start(key)
    return entry === undefined || entry.value === null ? init : entry.value as T
  })
  // The old control's cleanup runs before the new one's effect, and after the new one read the value above.
  useEffect(() => (key === null ? undefined : store.hold(key, value, setValue)), [store, key, value])
  /** Kept at once, not at the next render: a control removed by then has already handed over the new value. */
  const set = (next: Next<T>) => {
    const to = key === null ? next : store.put(key, next, setValue)
    setValue(key?.startsWith(PAGE) === true ? next : to)
  }
  return [value, set] as const
}

/** What was typed for `action`, under its exact terms (`rail`: in the sidebar, else on the page). */
export const useDraft = (ctx: object, action: Terms, rail: boolean) =>
  useCarried<Readonly<Record<string, string>>>(ctx, rail ? termsKey(action, DRAFT) : onPage(termsKey(action, DRAFT)), {})

/** While mounted, a page form that goes off show (another Unit is opened) is as it was when it is shown again. */
export function useKeptForms(ctx: object): void {
  const store = storeOf(scopeOf(ctx))
  useEffect(() => store.keepPage(), [store])
}

/** Once `action` was recorded in request scope `scope`, nothing opened or typed for it comes back. */
export const forgetForm = (scope: object, action: Terms): void => {
  storeOf(scope).put(termsKey(action, DRAFT), {})
  storeOf(scope).spend(onPage(termsKey(action, '')).slice(0, -'""]'.length))
}

/** Keep drafts while the inbox of chat scope `scope` offers their terms; `items` undefined: not read, so nothing changes. */
export function useAskedDrafts(ctx: object, scope: string, items: readonly InboxItemV2[] | undefined): void {
  const store = storeOf(scopeOf(ctx))
  useEffect(() => {
    if (items !== undefined) store.ask(scope, new Set(items.flatMap(i => i.actions.filter(a => a.enabled).map(a => termsKey(a, DRAFT)))))
  }, [store, scope, items])
}
