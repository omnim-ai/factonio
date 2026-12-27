// The owner's choice on one rejected review round (`InboxItemV2.rejection_choice`): the served dismiss or undo control
// beside the item's Countersign, and the inline handoff to its exact review on the signed-in Hermes Dashboard. Every
// word of the terms, the effect and the path is served. Nothing here submits: revealing, copying and cancelling decide
// nothing, and Desktop never posts the served action.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent, ReactNode } from 'react'
import { actionId, useActionExecutor } from '../../api/actions'
import { onPage, useCarried } from '../../api/carried'
import { copyText, useFocusWhen } from '../../api/host'
import type { Go } from '../../api/host'
import { laneOf } from '../../api/lanes'
import { useStatusQuery } from '../../api/live'
import { useEffect, useRef, useState } from '../../api/runtime'
import { hasCapability } from '../../api/v2'
import { disclosureButtonId } from '../../components/Disclosure'
import { marked } from '../../components/Marked'
import type { ActionV2, InboxItemV2, RejectionChoiceV2, StatusResponse } from '../../types/api.generated'

const KINDS: ReadonlySet<string> = new Set(['review_rejection', 'specialist_rejection'])
/** The sidebar's `Being handled` disclosure (`NeedsStack`). */
export const HANDLED_ID = 'fc2-handled-list'
const OLDER = 'Dismissal unavailable. Update Factonio, then reload Hermes.'
const NO_CHOICE = 'Dismissal unavailable. Factonio cannot offer it for this round.'

/** The served choice (an older backend serves none). */
export const rejectionChoice = (item: InboxItemV2 | undefined): RejectionChoiceV2 | null => item?.rejection_choice ?? null

/** Whether the item is a dismissed rejection: its open choice is the undo. */
export const isDismissed = (item: InboxItemV2 | undefined): boolean => rejectionChoice(item)?.action.pins['choice'] === 'undo'

const SIGNS: ReadonlySet<string> = new Set(['countersign', 'countersign_specialists'])

/** `actions` beside the item's choice: a dismissed round shows its undo in place of the served disabled Countersign; any
 * other disabled action keeps its place and reason. */
export const besideChoice = (item: InboxItemV2 | undefined, actions: readonly ActionV2[]): readonly ActionV2[] =>
  (isDismissed(item) ? actions.filter(a => a.enabled || !SIGNS.has(a.kind)) : actions)

/** `besideChoice`, split for an open choice: the Countersign it is paired with, then every other action (Land, …), which
 * stays outside the pair. Without a choice nothing is split. */
export function pairOf(item: InboxItemV2 | undefined, actions: readonly ActionV2[]): readonly [readonly ActionV2[], readonly ActionV2[]] {
  const acts = besideChoice(item, actions)
  return rejectionChoice(item) === null ? [acts, []] : [acts.filter(a => SIGNS.has(a.kind)), acts.filter(a => !SIGNS.has(a.kind))]
}

const ownerInput = (status: StatusResponse | undefined): string | null => {
  const dashboard = status?.decision_support?.dashboard
  return dashboard === undefined || dashboard.owner_input ? null : `Owner confirmation is unavailable on this Dashboard now. ${dashboard.reason ?? ''}`.trim()
}

type Copied = 'copied' | 'failed' | null
const COPY_STATUS = {
  copied: 'Path copied. No decision made.',
  failed: 'Could not copy. Select the path and copy it manually.',
  none: 'Paste this path after your Dashboard address.',
} as const

/** The review's terms, its `effect` (unless the control already says it) and its copyable Dashboard path; Escape or `Cancel` closes it with nothing decided. */
function Handoff({ ctx, id, choice, effect, blocked, compact, focus, onClose }: { ctx: PluginContext; id: string; choice: RejectionChoiceV2; effect: string | null; blocked: string | null; compact: boolean; focus: Go; onClose: () => void }) {
  const [copied, setCopied] = useState<Copied>(null)
  const heading = useFocusWhen<HTMLHeadingElement>(focus)
  const pathRef = useRef<HTMLTextAreaElement | null>(null)
  const onKeyDown = (e: KeyboardEvent<HTMLElement>) => {
    if (e.key !== 'Escape') return
    e.preventDefault()
    e.stopPropagation()
    onClose()
  }
  const copy = () => {
    void copyText(ctx, choice.review_path, 'review path').then(ok => {
      setCopied(ok ? 'copied' : 'failed')
      if (!ok) pathRef.current?.select?.()
    })
  }
  const btn = `fc2-btn${compact ? ' fc2-btn--sm' : ''}`
  return <section id={id} className="fc2-rej-hand" aria-labelledby={`${id}-h`} data-part="rejection-handoff" onKeyDown={onKeyDown}>
    <h4 key="h" id={`${id}-h`} ref={heading} tabIndex={-1} className="fc2-rej-h">{'Review in Hermes Dashboard'}</h4>
    <p key="p" className="fc2-help">{'Use your signed-in Dashboard. Nothing changes until you confirm there.'}</p>
    <pre key="t" className="fc2-rej-terms">{marked(choice.terms, true)}</pre>
    {effect === null ? null : <p key="e" className="fc2-help" data-part="effect">{marked(effect)}</p>}
    {blocked === null ? null : <p key="b" className="fc2-err" data-part="owner-input">{marked(blocked)}</p>}
    <label key="l" className="fc2-rej-path"><span key="n">{'Review path'}</span><textarea key="v" ref={pathRef} className="fc2-in" readOnly rows={3} value={choice.review_path} /></label>
    <div key="a" className="fc2-rej-row">
      <button key="c" type="button" className={btn} data-action="copy-review-path" onClick={copy}>{'Copy path'}</button>
      <button key="x" type="button" className={btn} data-action="cancel-review" onClick={onClose}>{'Cancel'}</button>
    </div>
    <p key="s" className="fc2-help" role="status" data-part="copy-status">{COPY_STATUS[copied ?? 'none']}</p>
  </section>
}

const regionId = (itemId: string, rail: boolean) => `fc2-rej-${itemId}${rail ? '-rail' : ''}`
const buttonId = (itemId: string, rail: boolean) => `${regionId(itemId, rail)}-b`

/** The id of an item's row head in the sidebar. */
export const headId = (itemId: string): string => `fc2-q-${itemId}`

/** Where focus goes when a refresh removed the row that held it: in the sidebar the item's own question while it is
 * pending, else the lane it moved to (its name and count); in the Inspector the item's own control. */
function refocus(itemId: string, rail: boolean): void {
  const doc = globalThis.document
  if (typeof doc?.getElementById !== 'function' || (doc.activeElement !== null && doc.activeElement !== doc.body)) return
  const head = doc.getElementById(headId(itemId))
  const target = !rail ? doc.getElementById(buttonId(itemId, rail)) : head?.closest('.fc2-asks') ? head : doc.getElementById(disclosureButtonId(HANDLED_ID))
  target?.focus?.({ preventScroll: true })
}

/** Tracks whether focus is inside, and hands it on (`refocus`) when this control is removed while holding it. */
function useFocusHandover(itemId: string, rail: boolean) {
  const insideRef = useRef(false)
  useEffect(() => () => {
    if (insideRef.current) setTimeout(() => { refocus(itemId, rail) }, 0)
  }, [itemId, rail])
  return { onFocus: () => { insideRef.current = true }, onBlur: () => { insideRef.current = false } }
}

/** Why the choice waits: this round's Countersign is being sent or was recorded, from any surface; null when it may open. */
function useTaken(ctx: PluginContext, item: InboxItemV2): string | null {
  const executor = useActionExecutor(ctx)
  const signs = item.actions.filter(a => a.enabled && SIGNS.has(a.kind))
  if (signs.some(a => executor.settled(a) !== null)) return 'Countersign was recorded for this round.'
  return signs.some(a => executor.busy(a)) ? 'Countersign is being sent for this round.' : null
}

interface Props {
  ctx: PluginContext
  item: InboxItemV2 | undefined
  /** The sidebar: small buttons. */
  compact?: boolean
  /** The served actions beside the choice (Countersign, with its own safeguards). */
  children?: ReactNode
}

/** The effect of a dismissal, or a dismissed round's stamp and standing, always beside its control. */
const lineOf = (item: InboxItemV2, choice: RejectionChoiceV2) =>
  (isDismissed(item) ? [item.lane_reason, item.sentence].filter(Boolean).join(' ') : choice.action.consequence_label)

/** The open handoff of one served `version`: a changed round closes it, so stale terms are never on show. In the sidebar it
 * stays open where a refresh moves its row, and takes the focus only as the owner opens it. */
function useHandoff(ctx: PluginContext, itemId: string, rail: boolean, version: string) {
  const [openFor, setOpenFor] = useCarried<{ readonly version: string; readonly go: Go } | null>(ctx, rail ? `handoff ${itemId}` : onPage(`handoff ${itemId}`), null)
  return [openFor?.version === version ? openFor.go : null, (open: boolean) => setOpenFor(open ? { version, go: {} } : null)] as const
}

function Choice({ ctx, item, choice, status, compact, children }: Props & { item: InboxItemV2; choice: RejectionChoiceV2; status: StatusResponse | undefined; compact: boolean }) {
  const [go, setOpen] = useHandoff(ctx, item.id, compact, String(choice.action.pins['version']))
  const [cancelled, setCancelled] = useState(false)
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  const focus = useFocusHandover(item.id, compact)
  const taken = useTaken(ctx, item)
  const open = go !== null && taken === null
  const id = regionId(item.id, compact)
  const toggle = () => { setCancelled(open); setOpen(!open) }
  const close = () => { toggle(); triggerRef.current?.focus?.() }
  return <div className="fc2-rej" data-rejection={item.id} data-offer={actionId(choice.action)} data-choice={String(choice.action.pins['choice'])} {...focus}>
    <p key="l" id={`${id}-why`} className="fc2-help" data-part="rejection-line">{marked(lineOf(item, choice))}</p>
    <div key="r" className="fc2-rej-row">
      <button key="b" ref={triggerRef} id={buttonId(item.id, compact)} type="button" className={`fc2-btn${compact ? ' fc2-btn--sm' : ''}`} data-action="review-rejection" aria-label={`${choice.action.label}: ${item.title} · ${choice.review}`}
        aria-describedby={`${id}-why`} aria-expanded={open ? 'true' : 'false'} aria-controls={open ? id : undefined} aria-disabled={taken === null ? undefined : 'true'} onClick={() => { if (taken === null) toggle() }}>{choice.action.label}</button>
      {children}
    </div>
    <p key="s" className="fc2-help fc2-rej-status" role="status">{taken ?? (cancelled ? 'Cancelled. No decision made.' : '')}</p>
    {open ? <Handoff key="h" ctx={ctx} id={id} choice={choice} effect={isDismissed(item) ? choice.action.consequence_label : null} blocked={ownerInput(status)} compact={compact} focus={go} onClose={close} /> : null}
  </div>
}

/**
 * The served actions of a rejection with the owner's choice before them; any other item's actions alone. A current
 * rejection without a served choice says dismissal is unavailable; nothing is inferred.
 */
export function RejectionChoice({ ctx, item, compact = false, children }: Props) {
  const status = useStatusQuery(ctx).status.data
  if (item === undefined || !KINDS.has(item.kind)) return <>{children}</>
  const served = hasCapability(status, 'rejection_dismissal')
  const choice = served ? rejectionChoice(item) : null
  if (choice !== null) return <Choice ctx={ctx} item={item} choice={choice} status={status} compact={compact}>{children}</Choice>
  return <>
    {children}
    {status === undefined || laneOf(item) !== 'needs_you' ? null : <p key="na" className="fc2-help fc2-rej-na" data-part="rejection-unavailable">{served ? NO_CHOICE : OLDER}</p>}
  </>
}
