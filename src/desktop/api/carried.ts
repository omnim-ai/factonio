// What the owner opened or typed in a sidebar control, kept in memory under the control's exact terms. A refresh that moves the
// control mounts it anew in another place, in the render that removes the old one: the new one starts from what the old one
// had, and a change made by either reaches whichever is mounted. It goes with its last control, except typed text (a draft)
// while an inbox read still offers its very terms: a fold, another question or a failed post never lose it.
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
interface Kept { value: unknown; readonly copies: Set<Copy> }

const isBlank = (draft: unknown): boolean => Object.values(draft as Readonly<Record<string, string>>).every(v => v === '')

class Carried {
  private readonly kept = new Map<string, Kept>()
  /** The drafts each inbox (by chat scope) offers the terms of, as last read. */
  private readonly asked = new Map<string, Set<string>>()

  get(key: string): Kept | undefined { return this.kept.get(key) }

  /** `copy` is mounted with `value`; the answer lets go of it. */
  hold(key: string, value: unknown, copy: Copy): () => void {
    const entry = getOrCreate(this.kept, key, () => ({ value, copies: new Set<Copy>() }))
    entry.value = value
    entry.copies.add(copy)
    return () => {
      entry.copies.delete(copy)
      if (entry.copies.size > 0) return
      if ([...this.asked.values()].some(keys => keys.has(key)) && !isBlank(entry.value)) boundedSet(this.kept, key, entry, KEPT)
      else this.kept.delete(key)
    }
  }

  /** `value`, at once in every mounted copy. */
  put(key: string, value: unknown): void {
    const entry = this.kept.get(key)
    if (entry === undefined) return
    entry.value = value
    for (const copy of entry.copies) copy(value as never)
    if (entry.copies.size === 0 && isBlank(value)) this.kept.delete(key)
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
    const entry = key === null ? undefined : store.get(key)
    return entry === undefined ? init : entry.value as T
  })
  // The old control's cleanup runs before the new one's effect, and after the new one read the value above.
  useEffect(() => (key === null ? undefined : store.hold(key, value, setValue)), [store, key, value])
  /** Kept at once, not at the next render: a control removed by then has already handed over the new value. */
  const set = (next: T | ((prev: T) => T)) => {
    const entry = key === null ? undefined : store.get(key)
    const to = entry !== undefined && typeof next === 'function' ? next(entry.value as T) : next
    setValue(to)
    if (key !== null) store.put(key, to)
  }
  return [value, set] as const
}

/** What was typed for `action`, under its exact terms (`key` null: on the page, where nothing moves). */
export const useDraft = (ctx: object, action: Terms, keep: boolean) =>
  useCarried<Readonly<Record<string, string>>>(ctx, keep ? termsKey(action, DRAFT) : null, {})

/** Once `action` was recorded in request scope `scope`, nothing typed for it comes back. */
export const forgetDraft = (scope: object, action: Terms): void => { storeOf(scope).put(termsKey(action, DRAFT), {}) }

/** Keep drafts while the inbox of chat scope `scope` offers their terms; `items` undefined: not read, so nothing changes. */
export function useAskedDrafts(ctx: object, scope: string, items: readonly InboxItemV2[] | undefined): void {
  const store = storeOf(scopeOf(ctx))
  useEffect(() => {
    if (items !== undefined) store.ask(scope, new Set(items.flatMap(i => i.actions.filter(a => a.enabled).map(a => termsKey(a, DRAFT)))))
  }, [store, scope, items])
}
