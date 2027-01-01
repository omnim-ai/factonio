import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode, RefObject } from 'react'
import { useFocusWhen } from '../../api/host'
import type { Go } from '../../api/host'
import { RETRY_KIND, inboxItemHref, itemHref, pageHref } from '../../api/routes'
import { host } from '../../api/runtime'
import { actionId, rowActions, useActionExecutor, useFailedPosts } from '../../api/actions'
import { hasFollowUp, laneOf } from '../../api/lanes'
import type { Lane } from '../../api/lanes'
import { taxonomyLabel } from '../../api/v2'
import { ActionControl } from '../../components/ActionControl'
import { ErrorLine, progressOf } from '../../components/actionParts'
import { CHEVRON } from '../../components/Disclosure'
import { Glyph } from '../../components/Glyph'
import type { GlyphKind } from '../../components/Glyph'
import { marked } from '../../components/Marked'
import { receiptLine } from '../../components/Receipt'
import { plural } from '../../pure/formatters'
import type { ActionV2, InboxItemV2, InterventionConditionV2, TaxonomyResponse } from '../../types/api.generated'
import { NavLink } from '../rail/NavLink'
import { ArchiveWorkstream } from '../rail/WorkstreamMenu'
import { InterventionCard, presentedIntervention, revealControl, typeLabel } from './InterventionCard'
export const headId = (itemId: string): string => `fc2-q-${itemId}`
import { createdAgo } from './text'

interface ItemLink { readonly label: string; readonly href: string }

/**
 * Where an item leads (spec URL scheme, `inboxItemHref`): a workstream item opens the Inspector, a harness item
 * the repo's harness drawer, an audit finding the flagged Ledger (also offered when the finding names a workstream).
 */
export function itemLinks(item: InboxItemV2): ItemLink[] {
  const links: ItemLink[] = []
  const href = inboxItemHref(item)
  if (item.workstream) links.push({ label: 'Open in the Inspector', href })
  else if (item.kind === 'approve_harness' && item.repo) links.push({ label: 'Open harness', href })
  if (item.kind === 'audit_finding') links.push({ label: 'View in the Ledger', href: pageHref({ tab: 'ledger', preset: 'flagged' }) })
  return links
}

function Chips({ item, taxonomy }: { item: InboxItemV2; taxonomy: TaxonomyResponse | undefined }) {
  const when = createdAgo(item.created_ms)
  return <div className="fc2-item-meta">
    <span key="k" className="fc2-chip">{taxonomyLabel(taxonomy, 'inbox_kinds', item.kind)}</span>
    {item.repo ? <span key="r" className="fc2-chip" data-chip="repo">{item.repo}</span> : null}
    {when ? <span key="t" className="fc2-chip-time" data-chip="time">{when}</span> : null}
  </div>
}

/** An item's ways out: its links (Inspector, harness, Ledger) and `Archive workstream…` when it names one. */
export function ItemLinks({ ctx, item }: { ctx: PluginContext; item: InboxItemV2 }) {
  return <div className="fc2-links">
    {itemLinks(item).map(l => <button key={l.label} type="button" className="fc2-link" data-action="open-link" data-href={l.href} onClick={() => host.navigate(l.href)}>{l.label}</button>)}
    {item.workstream ? <ArchiveWorkstream key="archive" ctx={ctx} ws={{ workstream: item.workstream, title: item.workstream }} /> : null}
  </div>
}

const domSafe = (id: string) => id.replace(/[^A-Za-z0-9_-]+/g, '-')

interface HeadProps { item: InboxItemV2; open: boolean; bodyId: string; onToggle: () => void; rail: boolean; focus: unknown; go: Go | undefined; headRef: RefObject<HTMLButtonElement | null> | undefined; recorded: boolean; taxonomy: TaxonomyResponse | undefined }

const LANE_GLYPH: Readonly<Record<Lane, { tone: string; kind: GlyphKind; label: string }>> = {
  needs_you: { tone: 'warn', kind: 'dia', label: 'Needs you' },
  handled: { tone: 'muted', kind: 'ring', label: 'Being handled' },
  maintenance: { tone: 'muted', kind: 'dash', label: 'Maintenance' },
}

/** An item's lane glyph: the warn diamond for a blocker (once `recorded`, a muted ring), a muted ring (being handled) or
 * dash (maintenance). */
export function LaneGlyph({ item, recorded = false }: { item: InboxItemV2; recorded?: boolean }) {
  const g = recorded ? { tone: 'muted', kind: 'ring', label: 'Recorded' } as const : LANE_GLYPH[laneOf(item)]
  return <span className="fc2-tone" data-tone={g.tone}><Glyph kind={g.kind} label={g.label} /></span>
}

/** A blocker's check state in a few words (no registered Repository: as reported). */
function checkShort(c: InterventionConditionV2): string {
  const check = c.repo === null ? 'not_checked' : c.check
  if (check === 'present') return 'Still present'
  if (check === 'cleared') return 'Cleared, report out of date'
  if (check === 'unavailable') return 'The checkout could not be read'
  const age = createdAgo(c.reported_ms)
  return age ? `Reported ${age}, not checked since` : 'Reported, not checked since'
}

/** A needs-you item's served one-line `reason` (`AI review rejected: …`), else null (an older backend serves none). */
const servedReason = (item: InboxItemV2): string | null => {
  const r: unknown = item.reason
  return laneOf(item) === 'needs_you' && typeof r === 'string' && r.trim() !== '' ? r : null
}

/** The rail needs-you row's served reason, under its question (closed or open); once recorded, its receipt stands there instead. */
function Reason({ item, recorded }: { item: InboxItemV2; recorded: boolean }) {
  const reason = recorded ? null : servedReason(item)
  return reason === null ? null : <p className="fc2-item-reason" data-part="reason">{reason}</p>
}

/** A blocked card's type label, unless its served `reason` already leads with it. */
const summaryType = (item: InboxItemV2, taxonomy: TaxonomyResponse | undefined): string | null => (servedReason(item) === null ? typeLabel(item, taxonomy) : null)

/**
 * A closed sidebar needs-you row's second line: what can be read before opening, from served fields only. A blocked
 * card: its type (unless its served `reason` already names it), the recommended option or the blocker's check state,
 * comments since and parked (an older backend: its served sentence); a gate its title alone (none).
 */
export function railSummary(item: InboxItemV2, taxonomy: TaxonomyResponse | undefined): string | null {
  if (item.kind !== 'reply_blocked') return null
  const iv = presentedIntervention(item)
  if (iv === null) return item.sentence
  const recId = iv.recommendation?.option_id ?? null
  const rec = recId === null ? undefined : iv.options.find(o => o.id === recId)
  return [
    summaryType(item, taxonomy),
    rec === undefined ? null : `Recommended: ${rec.label}`,
    iv.condition === null ? null : checkShort(iv.condition),
    iv.replies_since > 0 ? `${plural(iv.replies_since, 'comment', 'comments')} since this was raised` : null,
    iv.parked === null ? null : `Parked after ${plural(iv.parked.recurrences, 'block', 'blocks')}`,
  ].filter(Boolean).join(' \u00b7 ')
}

/** Under the title: the served `lane_reason` of a maintenance item, else the served sentence; on a closed rail
 * needs-you head its summary (`railSummary`). An opened rail item says it all in its card. */
function headSub(item: InboxItemV2, rail: boolean, open: boolean, taxonomy: TaxonomyResponse | undefined): string | null {
  if (rail && open) return null
  const lane = laneOf(item)
  if (lane === 'maintenance') return item.lane_reason || item.sentence
  return rail && lane === 'needs_you' ? railSummary(item, taxonomy) : item.sentence
}

function headCtx(item: InboxItemV2, open: boolean, rail: boolean): ReactNode {
  return open || rail || hasFollowUp(item) ? null : item.context
}

/** A rail row's title: the served decision question or blocker in full (an intervention's `headline`), else the
 * item's title; a Retry-limit decision names its Unit in full (its question is decided in the dashboard). */
const railTitle = (item: InboxItemV2) => (item.kind === RETRY_KIND || (item.kind === 'decision' && item.unit_key) ? item.title : presentedIntervention(item)?.headline ?? item.title)

const HeadSub = ({ text, rail }: { text: string | null; rail: boolean }) => (text ? <span className="fc2-item-sub">{rail ? marked(text) : text}</span> : null)

/** The toggle row; an opened (routed) page item scrolls into view and takes focus on its head, once per opening (or
 * per `focus`, a reveal of an item without an action control). In the
 * rail the head is the headline in full and, closed, one summary line (`headSub`); opened, its card says the rest. */
function ItemHead({ item, open, bodyId, onToggle, rail, focus, go, headRef, recorded, taxonomy }: HeadProps) {
  // In the rail an item opens by its own head, by `Next` (`go`: this head) or by a reveal, whose focus goes to its card.
  const ref = useFocusWhen<HTMLButtonElement>(open && !rail, go ?? focus)
  const attach = (el: HTMLButtonElement | null) => {
    ref.current = el
    if (headRef) headRef.current = el
  }
  const ctx = headCtx(item, open, rail)
  return <button ref={attach} id={rail ? headId(item.id) : undefined} type="button" className="fc2-item-head" data-action="toggle-item" aria-expanded={open ? 'true' : 'false'} aria-controls={open ? bodyId : undefined} onClick={onToggle}>
    <LaneGlyph key="g" item={item} recorded={recorded} />
    <span key="t" className="fc2-item-text">
      <span key="title" className="fc2-item-title">{rail ? marked(railTitle(item)) : item.title}</span>
      <HeadSub key="s" text={recorded ? null : headSub(item, rail, open, taxonomy)} rail={rail} />
      {ctx ? <span key="c" className="fc2-item-ctx">{ctx}</span> : null}
    </span>
    {CHEVRON}
  </button>
}

/** Opens an item's unit in the sidebar (its Signal Spine, scrolled into view); never navigates. */
export type ShowUnit = (workstream: string, unitKey: string) => void

/** On the page an item's served actions have one owner, its row (`ItemActions`), so its opened card offers none. */
const onRow = (): readonly ActionV2[] => []
/** In the rail a needs-you item's served actions sit in its opened card, after the brief; other lanes act in `Work`. */
const railActions = (item: InboxItemV2): readonly ActionV2[] => (laneOf(item) === 'needs_you' ? rowActions(item.actions) : [])

/** `Show unit` (an item naming a unit, outside Maintenance) and its dashboard links. */
function RailLinks({ item, onShowUnit }: { item: InboxItemV2; onShowUnit: ShowUnit | undefined }) {
  const { workstream, unit_key: unitKey } = item
  const lane = laneOf(item)
  return <div className="fc2-links">
    {onShowUnit && workstream && unitKey && lane !== 'maintenance'
      ? <button key="unit" type="button" className="fc2-link" data-action="show-unit" onClick={() => onShowUnit(workstream, unitKey)}>{'Show unit'}</button>
      : null}
    {item.kind === 'decision' && workstream && unitKey && lane === 'needs_you'
      ? <NavLink key="inspect" href={inboxItemHref(item)}>Open in Inspector</NavLink> : null}
    <NavLink key="open" href={itemHref(item)}>{lane === 'handled' ? 'Open in Inspector' : 'Action in dashboard'}</NavLink>
  </div>
}

/** With any served action, the item has an action control to focus (draft buttons sit in the opened item). */
const hasActionControl = (item: InboxItemV2) => rowActions(item.actions).length > 0
/** A reveal focuses the first control in front: an opened rail item's card control (`revealControl`), else a row
 * action, else the head. */
function headTakesReveal(item: InboxItemV2, rail: boolean, open: boolean): boolean {
  if (rail && open) return revealControl(item, railActions(item), true) === null
  return rail || !hasActionControl(item)
}

interface ActionsProps { ctx: PluginContext; item: InboxItemV2; rail: boolean; focus: unknown }

/** The page row owns its controls. The rail shows them in the opened card. */
function ItemActions({ ctx, item, rail, focus }: ActionsProps) {
  const actions = rowActions(item.actions)
  if (rail || item.kind === 'decision' || actions.length === 0) return null
  return <div className="fc2-item-act">
    {actions.map((a, i) => <ActionControl key={actionId(a)} ctx={ctx} action={a} topic={item.kind} focus={i === 0 ? focus : undefined} />)}
  </div>
}

export interface InboxItemProps {
  ctx: PluginContext
  item: InboxItemV2
  open: boolean
  onToggle: () => void
  taxonomy: TaxonomyResponse | undefined
  /** `rail`: the sidebar's flat item (closed, its question; only an opened needs-you item acts). */
  variant?: 'page' | 'rail'
  /** Truthy (and changed): the item's first action (else its head) scrolls into view and takes focus (a sidebar reveal). */
  focus?: unknown
  /** Rail only: a deliberate move to this row (`Next`, a close, `Shared Harness`): its head takes focus, once. */
  go?: Go | undefined
  /** A sidebar reveal's handles on this row and its head, to check where focus landed. */
  rowRef?: RefObject<HTMLLIElement | null>
  headRef?: RefObject<HTMLButtonElement | null>
  /** Rail only: `Show unit` in the expanded body of an item that names a unit. */
  onShowUnit?: ShowUnit
}

interface Said { readonly recorded: boolean; readonly line: string | null; readonly error: string | null }
const QUIET: Said = { recorded: false, line: null, error: null }

/** What a closed pending row says of the decision its hidden controls share, wherever it was sent from: what is outstanding, else its
 * receipt until fresh reads retire it (`recorded`: it no longer asks), else why the last post failed. */
function useFeedback(ctx: PluginContext, item: InboxItemV2, closed: boolean): Said {
  const executor = useActionExecutor(ctx)
  const failed = useFailedPosts(ctx)
  if (!closed || laneOf(item) !== 'needs_you') return QUIET
  const actions = rowActions(item.actions)
  const recorded = executor.handled(item)
  const settled = actions.map(a => executor.settled(a)).find(s => s?.mine === true && (recorded || s.phase !== 'reconciled'))
  const progress = actions.map(a => progressOf(executor.busy(a), executor.refreshing(a), false)).find(p => p !== null)
  const line = progress ?? (settled == null ? null : receiptLine(settled))
  return { recorded, line, error: line === null ? actions.map(a => failed.get(actionId(a))).find(e => e !== null) ?? null : null }
}

/** One polite region from sending to receipt, so each change is announced. */
const Feedback = ({ line, error }: Said) => <>
  {line === null ? null : <p key="s" className="fc2-item-reason" role="status" data-part="progress">{marked(line)}</p>}
  {error === null ? null : <div key="e" className="fc2-item-reason"><ErrorLine error={error} /></div>}
</>

/** One inbox row: title, sentence, context, chips and its served `actions[]`; expanding shows the detail and its link.
 * After an answer it is the item its card shows (`useCurrentItem`). */
export function InboxItem({ ctx, item: listed, open, onToggle, taxonomy, variant = 'page', focus, go, rowRef, headRef, onShowUnit }: InboxItemProps) {
  const item = listed
  const bodyId = `fc2-ib-${domSafe(item.id)}`
  const rail = variant === 'rail'
  const expanded = open || hasFollowUp(item)
  const said = useFeedback(ctx, item, rail && !expanded)
  return <li ref={rowRef} className="fc2-item" data-variant={variant} data-id={item.id} data-kind={item.kind} data-needs={String(item.needs_you)} data-lane={laneOf(item)} data-open={String(open)}>
    <div key="main" className="fc2-item-main">
      <div key="lead" className="fc2-item-lead">
        <ItemHead key="head" item={item} open={open} bodyId={bodyId} onToggle={onToggle} rail={rail} focus={headTakesReveal(item, rail, open) ? focus : undefined} go={go} headRef={headRef} recorded={said.recorded} taxonomy={taxonomy} />
        {rail ? null : <Chips key="chips" item={item} taxonomy={taxonomy} />}
      </div>
      {rail ? <Reason key="reason" item={item} recorded={said.recorded} /> : null}
      <Feedback key="said" {...said} />
      <ItemActions key="foot" ctx={ctx} item={item} rail={rail} focus={focus} />
    </div>
    {expanded ? <ItemBody ctx={ctx} item={item} bodyId={bodyId} open={open} variant={variant} onShowUnit={onShowUnit} focus={focus} /> : null}
  </li>
}

/** A quiet follow-up stays available; only the expanded row owns the links. */
function ItemBody({ ctx, item, bodyId, open, variant, onShowUnit, focus }: Pick<InboxItemProps, 'ctx' | 'item' | 'open' | 'variant' | 'focus'> & { bodyId: string; onShowUnit: ShowUnit | undefined }) {
  const rail = variant === 'rail'
  return <div className="fc2-item-body" id={bodyId}>
    <InterventionCard key="card" ctx={ctx} item={item} variant={rail ? 'rail' : 'page'} actions={rail ? railActions : onRow} actionsElsewhere={!rail} focus={focus} />
    {!open ? null : rail ? <RailLinks item={item} onShowUnit={onShowUnit} /> : <ItemLinks ctx={ctx} item={item} />}
  </div>
}
