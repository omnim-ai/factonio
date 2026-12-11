import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode, RefObject } from 'react'
import { prefillReply, useFocusWhen } from '../../api/host'
import type { ReplyPlacement } from '../../api/host'
import { inboxItemHref, itemHref, pageHref } from '../../api/routes'
import { host, useState } from '../../api/runtime'
import { actionId } from '../../api/actions'
import { laneOf } from '../../api/lanes'
import type { Lane } from '../../api/lanes'
import { taxonomyLabel } from '../../api/v2'
import { ActionControl } from '../../components/ActionControl'
import { CHEVRON } from '../../components/Disclosure'
import { Glyph } from '../../components/Glyph'
import type { GlyphKind } from '../../components/Glyph'
import { KeyValue } from '../../components/KeyValue'
import { fmtAgo } from '../../pure/formatters'
import type { InboxItemV2, TaxonomyResponse } from '../../types/api.generated'
import { NavLink } from '../rail/NavLink'
import { ArchiveWorkstream } from '../rail/WorkstreamMenu'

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

/** The chat reply prefilled for a `reply_blocked` item (never sent): the card, its block reason, an answer stub. */
export function replyPrompt(item: Pick<InboxItemV2, 'card_id' | 'title' | 'context'>): string {
  const head = `Re: Factonio card${item.card_id ? ` ${item.card_id}` : ''} (${item.title})`
  const quote = item.context ? `> ${item.context.trim().replace(/\s*\n\s*/g, ' ')}\n` : ''
  return `${head}\n${quote}\nMy answer: `
}

const REPLY_FEEDBACK: Readonly<Record<ReplyPlacement, string>> = {
  composer: 'Reply started in the chat composer. Finish it there and send it.',
  clipboard: 'No chat composer is open; the reply prompt is on your clipboard. Paste it into the thread.',
  failed: 'No chat composer is open and the reply prompt could not be copied.',
}

/** `Reply in chat`: prefills (never sends) the chat composer beside the pane and keeps the owner in the chat. */
export function ReplyInChat({ ctx, item, compact = false, focus }: { ctx: PluginContext; item: InboxItemV2; compact?: boolean; focus?: unknown }) {
  const [placed, setPlaced] = useState<ReplyPlacement | null>(null)
  const ref = useFocusWhen<HTMLButtonElement>(focus)
  return <div className="fc2-reply">
    <button key="b" ref={ref} type="button" className={compact ? 'fc2-btn fc2-btn--sm' : 'fc2-btn fc2-btn--pri'} data-action="reply-in-chat" aria-label={compact ? `Reply in chat: ${item.title}` : undefined}
      onClick={() => { void prefillReply(ctx, replyPrompt(item)).then(setPlaced) }}>
      {'Reply in chat'}
    </button>
    <p key="s" className={placed === 'failed' ? 'fc2-err' : 'fc2-help'} role="status" data-placed={placed ?? undefined}>{placed === null ? '' : REPLY_FEEDBACK[placed]}</p>
  </div>
}

/** A served `created_ms` as an age (`5m ago`); none when unknown. */
export const createdAgo = (ms: number | null): string | null => (ms === null ? null : fmtAgo(new Date(ms).toISOString()))

function Chips({ item, taxonomy }: { item: InboxItemV2; taxonomy: TaxonomyResponse | undefined }) {
  const when = createdAgo(item.created_ms)
  return <div className="fc2-item-meta">
    <span key="k" className="fc2-chip">{taxonomyLabel(taxonomy, 'inbox_kinds', item.kind)}</span>
    {item.repo ? <span key="r" className="fc2-chip" data-chip="repo">{item.repo}</span> : null}
    {when ? <span key="t" className="fc2-chip-time" data-chip="time">{when}</span> : null}
  </div>
}

/** An item's facts and ways out; `children` (e.g. its actions) sit between the facts and the links. */
export function ItemDetail({ ctx, item, children }: { ctx: PluginContext; item: InboxItemV2; children?: ReactNode }) {
  const rows: [string, string][] = []
  if (item.workstream) rows.push(['Workstream', item.workstream])
  if (item.unit_key) rows.push(['Unit', item.unit_key])
  if (item.repo) rows.push(['Repository', item.repo])
  if (item.card_id) rows.push(['Card', item.card_id])
  if (item.created_ms !== null) rows.push(['Since', new Date(item.created_ms).toLocaleString()])
  return <>
    {item.context ? <p key="c" className="fc2-item-context">{item.context}</p> : null}
    <KeyValue key="kv" rows={rows} />
    {item.kind === 'reply_blocked' ? <ReplyInChat key="reply" ctx={ctx} item={item} compact={laneOf(item) !== 'needs_you'} /> : null}
    {children}
    <div key="links" className="fc2-links">
      {itemLinks(item).map(l => <button key={l.label} type="button" className="fc2-link" data-action="open-link" data-href={l.href} onClick={() => host.navigate(l.href)}>{l.label}</button>)}
      {item.workstream ? <ArchiveWorkstream key="archive" ctx={ctx} ws={{ workstream: item.workstream, title: item.workstream }} /> : null}
    </div>
  </>
}

const domSafe = (id: string) => id.replace(/[^A-Za-z0-9_-]+/g, '-')

interface HeadProps { item: InboxItemV2; open: boolean; bodyId: string; onToggle: () => void; rail: boolean; focus: unknown; headRef: RefObject<HTMLButtonElement | null> | undefined }

const LANE_GLYPH: Readonly<Record<Lane, { tone: string; kind: GlyphKind; label: string }>> = {
  needs_you: { tone: 'warn', kind: 'dia', label: 'Needs you' },
  handled: { tone: 'muted', kind: 'ring', label: 'Being handled' },
  maintenance: { tone: 'muted', kind: 'dash', label: 'Maintenance' },
}

/** An item's lane glyph: the warn diamond for a blocker, a muted ring (being handled) or dash (maintenance). */
export function LaneGlyph({ item }: { item: InboxItemV2 }) {
  const g = LANE_GLYPH[laneOf(item)]
  return <span className="fc2-tone" data-tone={g.tone}><Glyph kind={g.kind} label={g.label} /></span>
}

/** Under the title: the served `lane_reason` of a maintenance item, else the served sentence; none on a rail
 * needs-you head (V1: title + actions only). */
function headSub(item: InboxItemV2, rail: boolean): string | null {
  const lane = laneOf(item)
  if (lane === 'maintenance') return item.lane_reason || item.sentence
  return rail && lane === 'needs_you' ? null : item.sentence
}

/** The served context under a closed page item (the rail shows it in the expanded body). */
const headCtx = (item: InboxItemV2, open: boolean, rail: boolean) => (open || rail ? null : item.context)

/** The toggle row; an opened (routed) item scrolls into view and takes focus on its head, once per opening (or per
 * `focus`, a reveal of an item without an action control). In the
 * rail a needs-you head is the title alone (V1: sentence, context and kind · repository · age open with the item);
 * a being-handled head keeps its served sentence. */
function ItemHead({ item, open, bodyId, onToggle, rail, focus, headRef }: HeadProps) {
  const ref = useFocusWhen<HTMLButtonElement>(open, focus)
  const attach = (el: HTMLButtonElement | null) => {
    ref.current = el
    if (headRef) headRef.current = el
  }
  const sub = headSub(item, rail)
  const ctx = headCtx(item, open, rail)
  return <button ref={attach} type="button" className="fc2-item-head" data-action="toggle-item" aria-expanded={open ? 'true' : 'false'} aria-controls={open ? bodyId : undefined} onClick={onToggle}>
    <LaneGlyph key="g" item={item} />
    <span key="t" className="fc2-item-text">
      <span key="title" className="fc2-item-title">{item.title}</span>
      {sub ? <span key="s" className="fc2-item-sub">{sub}</span> : null}
      {ctx ? <span key="c" className="fc2-item-ctx">{ctx}</span> : null}
    </span>
    {CHEVRON}
  </button>
}

/** Opens an item's unit in the sidebar (its Signal Spine, scrolled into view); never navigates. */
export type ShowUnit = (workstream: string, unitKey: string) => void

/** The rail item's expanded body: the served sentence and context, its chips, `Show unit` and the one way out (`↗`);
 * a maintenance item shows its chips and its gate in `Work`, where its actions live. */
function RailDetail({ item, taxonomy, onShowUnit }: { item: InboxItemV2; taxonomy: TaxonomyResponse | undefined; onShowUnit: ShowUnit | undefined }) {
  const { workstream, unit_key: unitKey } = item
  const lane = laneOf(item)
  return <>
    {lane === 'needs_you' ? <p key="s" className="fc2-item-context">{item.sentence}</p> : null}
    {item.context && item.context !== item.sentence ? <p key="c" className="fc2-item-context">{item.context}</p> : null}
    <Chips key="chips" item={item} taxonomy={taxonomy} />
    <div key="links" className="fc2-links">
      {onShowUnit && workstream && unitKey && lane !== 'maintenance'
        ? <button key="unit" type="button" className="fc2-link" data-action="show-unit" onClick={() => onShowUnit(workstream, unitKey)}>{'Show unit'}</button>
        : null}
      <NavLink key="open" href={itemHref(item)}>{lane === 'handled' ? 'Open in Inspector' : 'Open in Work'}</NavLink>
    </div>
  </>
}

/** Whether a rail `Reply in chat` shows; with any served action, the item has an action control to focus. */
const railReply = (item: InboxItemV2, rail: boolean) => rail && item.kind === 'reply_blocked'
const hasActionControl = (item: InboxItemV2, rail: boolean) => item.actions.length > 0 || railReply(item, rail)
/** In the rail only a needs-you item acts (maintenance actions live in `Work`); a reveal of an item with no action
 * control focuses its head. */
const showsActions = (item: InboxItemV2, rail: boolean) => !rail || laneOf(item) === 'needs_you'
const headTakesReveal = (item: InboxItemV2, rail: boolean) => !(showsActions(item, rail) && hasActionControl(item, rail))

interface ActionsProps { ctx: PluginContext; item: InboxItemV2; rail: boolean; focus: unknown; emphasis?: boolean }

/** The served actions (plus `Reply in chat` for a blocked card); in the rail compact, the first takes `focus`.
 * `emphasis`: the first action is the page's one filled button (`data-emphasis="primary"`). */
export function ItemActions({ ctx, item, rail, focus, emphasis = false }: ActionsProps) {
  const reply = railReply(item, rail)
  if (!hasActionControl(item, rail)) return null
  const density = rail ? 'compact' : 'regular'
  const target = rail ? item.title : undefined
  return <div className="fc2-item-act" data-emphasis={emphasis ? 'primary' : undefined}>
    {item.actions.map((a, i) => <ActionControl key={actionId(a)} ctx={ctx} action={a} density={density} target={target} focus={i === 0 ? focus : undefined} />)}
    {reply ? <ReplyInChat key="reply" ctx={ctx} item={item} compact focus={item.actions.length === 0 ? focus : undefined} /> : null}
  </div>
}

export interface InboxItemProps {
  ctx: PluginContext
  item: InboxItemV2
  open: boolean
  onToggle: () => void
  taxonomy: TaxonomyResponse | undefined
  /** `rail`: the sidebar's flat item (compact actions inline under the title; only needs-you items act). */
  variant?: 'page' | 'rail'
  /** Truthy (and changed): the item's first action (else its head) scrolls into view and takes focus (a sidebar reveal). */
  focus?: unknown
  /** A sidebar reveal's handles on this row and its head, to check where focus landed. */
  rowRef?: RefObject<HTMLLIElement | null>
  headRef?: RefObject<HTMLButtonElement | null>
  /** Rail only: `Show unit` in the expanded body of an item that names a unit. */
  onShowUnit?: ShowUnit
}

/** One inbox row: title, sentence, context, chips and its served `actions[]`; expanding shows the detail and its link. */
export function InboxItem({ ctx, item, open, onToggle, taxonomy, variant = 'page', focus, rowRef, headRef, onShowUnit }: InboxItemProps) {
  const bodyId = `fc2-ib-${domSafe(item.id)}`
  const rail = variant === 'rail'
  return <li ref={rowRef} className="fc2-item" data-variant={variant} data-id={item.id} data-kind={item.kind} data-needs={item.needs_you ? 'true' : 'false'} data-lane={laneOf(item)} data-open={open ? 'true' : 'false'}>
    <div key="main" className="fc2-item-main">
      <div key="lead" className="fc2-item-lead">
        <ItemHead key="head" item={item} open={open} bodyId={bodyId} onToggle={onToggle} rail={rail} focus={headTakesReveal(item, rail) ? focus : undefined} headRef={headRef} />
        {rail ? null : <Chips key="chips" item={item} taxonomy={taxonomy} />}
      </div>
      {showsActions(item, rail) ? <ItemActions key="act" ctx={ctx} item={item} rail={rail} focus={focus} /> : null}
    </div>
    {open ? <div key="body" className="fc2-item-body" id={bodyId}>{rail ? <RailDetail item={item} taxonomy={taxonomy} onShowUnit={onShowUnit} /> : <ItemDetail ctx={ctx} item={item} />}</div> : null}
  </li>
}
