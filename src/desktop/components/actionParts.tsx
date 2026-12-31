// What every action control shares: the run (one source of progress for all copies, `api/actions.ts`), the hold timer,
// the served input field and the lines beside a control (progress, error).
import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent, KeyboardEvent, MouseEvent, PointerEvent, RefObject } from 'react'
import { actionId, inputErrors, useActionExecutor, useFailedPosts } from '../api/actions'
import type { InputValues, Review } from '../api/actions'
import { termsKey, onPage } from '../api/carried'
import { onNavigate } from '../api/host'
import { useEffect, useQueryClient, useRef, useState } from '../api/runtime'
import type { ActionInputV2, ActionV2 } from '../types/api.generated'
import { marked } from './Marked'

export const HOLD_MS = 1000

export const domId = (action: ActionV2, part: string) => `fc2-act-${actionId(action).replace(/[^A-Za-z0-9_-]+/g, '-')}-${part}`

export interface Shared {
  ctx: PluginContext
  action: ActionV2
  compact: boolean
  /** The Inbox group to which a question receipt belongs. Never posted. */
  topic?: string | undefined
  /** The accessible name of the main button: the action and what it acts on (unset: its label). */
  name: string | undefined
  /** Truthy (and changed): the control now in front takes focus: the main button, or an open form's first field. */
  focus: unknown
  /** Called with the served result of a successful post. */
  onDone?: ((result: unknown) => void) | undefined
  /** A `none` action also shows its consequence under the button (not only as its title). */
  explain?: boolean | undefined
  /** Show the served consequence as visible help that describes the button (a one-click action). */
  help: boolean
  /** The control's root, and whether it held focus when its own post was answered (its receipt then takes it). */
  rootRef: RefObject<HTMLDivElement | null>
  handoffRef: { current: boolean }
}

/** Names a `part` of a control under its exact terms, for `useCarried`: the sidebar's and the page's stay apart. */
export const carryKey = ({ action, compact }: Pick<Shared, 'action' | 'compact'>, part: string): string =>
  (compact ? termsKey(action, part) : onPage(termsKey(action, part)))

/** One ref fits whichever control takes focus: an opener, a Confirm button, or a form's first field. */
export type Focusable = HTMLButtonElement & HTMLInputElement & HTMLTextAreaElement
export type FocusRef = RefObject<Focusable | null>

export const btn = (compact: boolean, extra = '') => `fc2-btn${compact ? ' fc2-btn--sm' : ''}${extra}`
export const density = (compact: boolean) => (compact ? 'compact' : undefined)

export const holdsFocus = (el: { contains?: (other: Node | null) => boolean } | null): boolean => {
  const active = globalThis.document?.activeElement ?? null
  return active !== null && typeof el?.contains === 'function' && el.contains(active)
}

/** Whether nothing holds focus: it went with a control that is gone or disabled. */
export const focusIsFree = (): boolean => {
  const doc = globalThis.document as Partial<Document> | undefined
  return doc?.activeElement == null || doc.activeElement === doc.body
}

/** What is outstanding on the action's decision, in words; null when nothing is. */
export const progressOf = (busy: boolean, refreshing: boolean, waits: boolean): string | null =>
  (refreshing ? 'Recorded; refreshing\u2026' : busy ? 'Sending\u2026' : waits ? 'Another choice on this decision is being sent\u2026' : null)

export function useActionRun({ ctx, action, topic, onDone, rootRef, handoffRef }: Pick<Shared, 'ctx' | 'action' | 'topic' | 'onDone' | 'rootRef' | 'handoffRef'>) {
  const client = useQueryClient()
  const [fields, setFields] = useState<Readonly<Record<string, string>>>({})
  /** Why the last attempt was refused before it was sent; a failed post is kept by the executor instead. */
  const [refused, setRefused] = useState<string | null>(null)
  const executor = useActionExecutor(ctx)
  const failedPosts = useFailedPosts(ctx)
  /** `invalid`: refused for its values, before anything was sent. */
  const run = async (values: InputValues): Promise<'done' | 'invalid' | 'failed'> => {
    setRefused(null)
    const out = await executor.run(action, values, client, () => { handoffRef.current = holdsFocus(rootRef.current) }, topic)
    if (out.ok) {
      setFields({})
      onDone?.(out.result)
      return 'done'
    }
    if ('skipped' in out) return 'failed'
    if (failedPosts.get(actionId(action)) === null) setRefused(out.error.message)
    setFields(out.fields ?? {})
    return out.fields === undefined ? 'failed' : 'invalid'
  }
  /** Whether `values` can be sent; else its fields say what is missing. */
  const check = (values: InputValues): boolean => {
    const errors = inputErrors(action, values)
    setFields(errors)
    setRefused(Object.values(errors)[0] ?? null)
    return Object.keys(errors).length === 0
  }
  /** `name` was edited: what an earlier attempt said of it is gone at once, not at the next press, which would move the
   * button from under a still pointer. */
  const amend = (name: string) => {
    setFields(prev => Object.fromEntries(Object.entries(prev).filter(([field]) => field !== name)))
    setRefused(null)
  }
  const own = executor.busy(action)
  const waits = executor.waits(action)
  /** Why its last post failed, whichever copy sent it. */
  const failed = failedPosts.get(actionId(action))
  return { busy: own || waits, own, review: executor.reviewOf(action), progress: progressOf(own, executor.refreshing(action), waits), failed, error: failed ?? refused, fields, check, amend, run }
}

export const ErrorLine = ({ error, id }: { error: string | null; id?: string | undefined }) =>
  error ? <p id={id} className="fc2-err" role="alert">{marked(error)}</p> : null

export const ProgressLine = ({ text }: { text: string | null }) =>
  (text === null ? null : <p className="fc2-help" role="status" data-part="progress">{text}</p>)

export function InputField({ id, input, value, error, onChange, inputRef }: { id: string; input: ActionInputV2; value: string; error: string | undefined; onChange: (v: string) => void; inputRef: FocusRef | undefined }) {
  const common = {
    ref: inputRef, id, className: 'fc2-in', name: input.name, value, maxLength: input.max_length, required: input.required,
    'aria-invalid': error ? 'true' as const : 'false' as const,
    onChange: (e: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => onChange(String(e.target.value)),
  }
  return <label className="fc2-field">
    <span key="l" className="fc2-label">
      {marked(input.label)}
      {input.required ? <span key="r" className="fc2-req">{' (required)'}</span> : null}
    </span>
    {input.type === 'multiline' ? <textarea key="i" {...common} /> : <input key="i" type="text" {...common} />}
    {error ? <span key="e" className="fc2-err">{marked(error)}</span> : null}
  </label>
}

const isHoldKey = (e: KeyboardEvent) => e.key === ' ' || e.key === 'Enter'
const isPrimary = (e: Partial<PointerEvent>) => (e.button ?? 0) === 0 && e.isPrimary !== false
/** A captured pointer (every touch) never leaves its button by event, so its position is checked instead. */
const isOutside = (e: PointerEvent): boolean => {
  const box = e.currentTarget.getBoundingClientRect()
  return e.clientX < box.left || e.clientX > box.right || e.clientY < box.top || e.clientY > box.bottom
}

/** An armed hold: its timer, and the review it was armed on, whose last read had started at `since`. */
interface Armed { readonly timer: ReturnType<typeof setTimeout>; readonly review: Review; readonly since: number }
const isOutdated = (review: Review, since: number): boolean => review.supply().started !== since

/** Drop an `armed` hold when the window loses focus, the page hides or navigates, its review is read again (every invalidation
 * does), a request starts (`busy`) or the control goes. */
function useDisarm(armed: Armed | null, busy: boolean, onDrop: () => void) {
  const dropRef = useRef(onDrop)
  useEffect(() => { dropRef.current = onDrop })
  useEffect(() => {
    if (armed === null) return undefined
    const { timer, review, since } = armed
    const doc = globalThis.document as Partial<Document> | undefined
    const drop = () => {
      clearTimeout(timer)
      dropRef.current()
    }
    if (busy) {
      drop()
      return undefined
    }
    const onVisibility = () => { if (doc?.visibilityState === 'hidden') drop() }
    globalThis.addEventListener?.('blur', drop)
    doc?.addEventListener?.('visibilitychange', onVisibility)
    const stops = [onNavigate(drop), review.onStart(() => { if (isOutdated(review, since)) drop() })]
    return () => {
      clearTimeout(timer)
      globalThis.removeEventListener?.('blur', drop)
      doc?.removeEventListener?.('visibilitychange', onVisibility)
      for (const stop of stops) stop()
    }
  }, [armed, busy])
}

/** What a hold button says beside it, each on one line: a hint that changed height could move the button from under the pointer.
 * `refreshing`: it was pressed while its review was being read. */
export const HOLD_HINT = { idle: 'Release early to cancel.', holding: 'Holding. Release to cancel.', canceled: 'Canceled. Nothing was sent.', refreshing: 'Review refreshing. Hold again.' } as const

interface HoldOn { readonly busy: boolean; readonly review: Review; readonly ready?: () => boolean }

/** The armed 1 s hold timer; it dies with focus: window blur, a hidden page, a navigation, a new read of its review, a request in
 * flight and unmount all disarm it, as do an early release, leaving the button, a lost pointer and Escape. It never arms while its
 * review is being read, and `ready` may refuse to arm it. */
export function useHold(post: () => void, { busy, review, ready = () => true }: HoldOn) {
  const [armed, setArmed] = useState<Armed | null>(null)
  const [last, setLast] = useState<'idle' | 'canceled' | 'refreshing'>('idle')
  const dropped = () => {
    setArmed(null)
    setLast('canceled')
  }
  useDisarm(armed, busy, dropped)
  const start = () => {
    if (armed !== null || busy || !ready()) return
    const { started: since, pending } = review.supply()
    setLast(pending ? 'refreshing' : 'idle')
    if (pending) return
    const timer = setTimeout(() => {
      if (isOutdated(review, since)) {
        dropped()
        return
      }
      setArmed(null)
      post()
    }, HOLD_MS)
    setArmed({ timer, review, since })
  }
  const cancel = () => {
    if (armed === null) return
    clearTimeout(armed.timer)
    dropped()
  }
  const escape = (e: KeyboardEvent) => {
    if (armed === null || e.key !== 'Escape') return
    e.preventDefault()
    e.stopPropagation()
    cancel()
  }
  return { holding: armed !== null, hint: armed === null ? last : 'holding' as const, cancel, escape, forget: () => setLast('idle'), handlers: holdHandlers({ armed: armed !== null, start, cancel, escape }) }
}

/** The hold button's handlers: no click, so a tap, a click or a synthetic click never submits. */
function holdHandlers({ armed, start, cancel, escape }: { armed: boolean; start: () => void; cancel: () => void; escape: (e: KeyboardEvent) => void }) {
  const onKey = (act: (e: KeyboardEvent) => void) => (e: KeyboardEvent) => {
    escape(e)
    if (!isHoldKey(e)) return
    e.preventDefault()
    act(e)
  }
  return {
    onPointerDown: (e: PointerEvent) => { if (isPrimary(e)) start() },
    onPointerMove: (e: PointerEvent) => { if (armed && isOutside(e)) cancel() },
    onPointerUp: cancel, onPointerLeave: cancel, onPointerCancel: cancel, onLostPointerCapture: cancel, onBlur: cancel,
    // A hold that was refused leaves the focus on the field that says why.
    onMouseDown: (e: MouseEvent) => { if (!armed) e.preventDefault() },
    onContextMenu: (e: MouseEvent) => { if (armed) e.preventDefault() },
    onKeyDown: onKey(e => { if (!e.repeat) start() }),
    onKeyUp: onKey(cancel),
  }
}
