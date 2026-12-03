import type { MouseEvent, ReactNode } from 'react'
import type { SidebarTrail } from '../../api/queries'
import { host } from '../../api/runtime'
import { ariaBool } from '../../components/DiagStrip'
import { Icon } from '../../components/Icons'
import { InlineSpans } from '../../components/InlineCode'
import { barrierStr, domSafe } from '../../pure/barrier'
import { isMechanicalVerifyDecision } from '../../pure/checks'
import { ROUTE_PATH, TRAIL_SB_TONE } from '../../pure/constants'
import { fmtTrailClock, phaseDisplayLabel } from '../../pure/formatters'
import { attentionFlagTitle, decisionTitleSpans, decisionTooltip, inlineTextSpans, trailEvidencePills } from '../../pure/labels'
import { resultTone } from '../../pure/trail'
import type { Card, TrailDecision } from '../../types/domain'

type TrailEvidencePill = ReturnType<typeof trailEvidencePills>[number]

// `superseded_by` is the list of superseding decision IDs (`trail.store`).
const supersededByText = (v: unknown) => (Array.isArray(v) ? v : []).join(', ')

function trailEvidenceChips(pills: readonly TrailEvidencePill[], max: number) {
  const chip = (p: TrailEvidencePill) => <span key={p.key} className="fc-sb-chip" data-ev={p.key} data-tone={p.tone || undefined} title={p.title}>
    {p.label ? `${p.label} ${p.text}` : p.text}
  </span>
  return [
    ...pills.slice(0, max).map(chip),
    pills.length > max
      ? <span key="more" className="fc-sb-chip" data-ev="more" title={pills.slice(max).map(p => p.title).join(', ')}>
        {`+${pills.length - max}`}
      </span>
      : null
  ]
}

function trailItemTop(d: TrailDecision, sup: boolean) {
  const tone = resultTone(d.result)
  const phase = barrierStr(d.phase)
  const result = barrierStr(d.result)
  return <div className="fc-sb-trail-top">
    <span className="fc-sb-tag" data-phase={phase || ''}>{phaseDisplayLabel(phase) || '—'}</span>
    <span className="fc-sb-tag" data-tone={TRAIL_SB_TONE[String(tone)] || undefined} data-result={result || ''}>
      {result || '—'}
    </span>
    {sup
          ? <span className="fc-sb-trail-sup" title={`Superseded by ${supersededByText(d.superseded_by)}`}>
            {'superseded'}
          </span>
          : null}
    <time className="fc-sb-trail-time" dateTime={d.ts ?? undefined} title={d.ts ?? undefined}>{fmtTrailClock(d.ts)}</time>
  </div>
}

function TrailItem({ d, why, hideCard }: { d: TrailDecision; why?: boolean; hideCard?: boolean }) {
  const whyText = why ? barrierStr(d.why) : null
  const sup = !!d.is_superseded
  const pills = trailEvidencePills(d, null).filter(p => !(hideCard && p.key === 'card_id'))
  const chips = trailEvidenceChips(pills, isMechanicalVerifyDecision(d.decision) ? 4 : 3)
  return <li className="fc-sb-trail-item" data-id={d.id} data-superseded={String(sup)}>
    {trailItemTop(d, sup)}
    <p className="fc-sb-trail-title" title={decisionTooltip(d.decision)}>
      <InlineSpans spans={decisionTitleSpans(d.decision)} />
    </p>
    {whyText ? <p className="fc-sb-trail-why"><InlineSpans spans={inlineTextSpans(whyText)} /></p> : null}
    {pills.length ? <div className="fc-sb-trail-ev">{chips}</div> : null}
  </li>
}

// Loading / error placeholder bars; null once the trail is ready.
function trailStripPlaceholder(trail: SidebarTrail) {
  if (trail.status === 'loading') {
    return <div className="fc-sb-trail">
      <button type="button" className="fc-sb-trail-toggle" data-action="toggle-trail" disabled={true} aria-busy="true">
        <Icon name="trail" />
        <span>{'Loading decisions…'}</span>
      </button>
    </div>
  }
  if (trail.status === 'error') {
    return <div className="fc-sb-trail">
      <button type="button" className="fc-sb-trail-toggle" data-action="retry-trail" title="Retry loading decisions" onClick={(e: MouseEvent<HTMLButtonElement>) => {
          e?.stopPropagation?.()
          trail.retry()
        }}>
        <span className="fc-sb-tone-attention"><Icon name="attention" /></span>
        <span style={{ flex: 1, minWidth: 0 }}>{'Decisions unavailable'}</span>
        <span className="fc-sb-tone-running">{'Retry'}</span>
      </button>
    </div>
  }
  return null
}

function trailPhaseSummary(ds: readonly TrailDecision[]) {
  const uniq = [...new Set(ds.map(d => phaseDisplayLabel(barrierStr(d.phase))).filter(Boolean))]
  return uniq.length > 3 ? `${uniq.slice(0, 3).join(' · ')} · +${uniq.length - 3}` : uniq.join(' · ')
}

function trailBadFlag(bad: readonly TrailDecision[]) {
  return bad.length
    ? <span className="fc-sb-trail-flag" title={attentionFlagTitle(bad)}>
      <Icon name="attention" size={10} />
      {String(bad.length)}
    </span>
    : null
}

function openTrailButton(workstream: string | null | undefined) {
  return <button type="button" data-action="open-trail" onClick={() => host.navigate(`${ROUTE_PATH}?workstream=${encodeURIComponent(workstream || '')}`)}>
    {'Open in Decision Trail ›'}
  </button>
}

function trailStripList(ds: readonly TrailDecision[], workstream: string | null | undefined, listId: string) {
  const cap = 5
  return <ul key="list" className="fc-sb-trail-list" id={listId} aria-label="Decisions for this workstream, newest first">
    {[
        ...ds.slice(0, cap).map(d => <TrailItem key={d.id} d={d} />),
        <li key="more" className="fc-sb-trail-more">
          <span>{ds.length > cap ? `+${ds.length - cap} older` : 'Full ledger'}</span>
          {openTrailButton(workstream)}
        </li>
      ]}
  </ul>
}

const trailListId = (workstream: string | null | undefined) => `fc-sb-trail-${domSafe(workstream || '__ungrouped')}`

// A Retry row for the lazy strip: a failed first load, or a failed refresh over cached rows.
function trailRetryRow(key: string, text: string, retry: () => unknown, id?: string) {
  return <div key={key} className="fc-sb-trail-more" id={id} role="status" data-role={key}>
    <span className="fc-sb-tone-attention"><Icon name="attention" /></span>
    <span style={{ flex: 1, minWidth: 0 }}>{text}</span>
    <button type="button" data-action="retry-trail" title="Retry loading decisions" onClick={() => { retry() }}>{'Retry'}</button>
  </div>
}

// The lazy strip's open body before rows are listed: loading, error with Retry, or empty.
function lazyTrailBody(trail: SidebarTrail, workstream: string | null | undefined, listId: string) {
  if (trail.status === 'loading') return <p key="body" className="fc-sb-trail-none" id={listId} role="status" aria-busy="true">{'Loading decisions…'}</p>
  if (trail.status === 'error') return trailRetryRow('trail-error', 'Decisions unavailable', trail.retry, listId)
  return <div key="body" className="fc-sb-trail-more" id={listId}>
    <span>{'No decisions recorded'}</span>
    {openTrailButton(workstream)}
  </div>
}

// An open lazy strip whose background refresh failed keeps its cached rows beneath this notice.
const staleTrailNotice = (trail: SidebarTrail, open: boolean) => (open && trail.status === 'ready' && trail.stale ? trailRetryRow('trail-stale', 'Couldn’t refresh decisions. Showing earlier results.', trail.retry) : null)

// Summary mode: a closed strip is a plain "Decisions" toggle that fetches nothing; opening it loads
// the workstream's trail and shows loading, error + Retry, empty, or the populated strip.
function LazyTrailStrip({ workstream, trail, open, onToggle }: { workstream: string | null | undefined; trail: SidebarTrail; open: boolean; onToggle: () => void }) {
  const ds = trail.status === 'ready' ? trail.byWorkstream.get(workstream || '') || [] : []
  const notice = staleTrailNotice(trail, open)
  if (open && ds.length) return populatedTrailStrip(ds, workstream, open, onToggle, notice)
  const listId = trailListId(workstream)
  return <div className="fc-sb-trail" data-workstream={workstream || ''}>
    <button key="toggle" type="button" className="fc-sb-trail-toggle" data-action="toggle-trail" aria-expanded={ariaBool(open)} aria-controls={open ? listId : undefined} onClick={onToggle}>
      <Icon name="chev" className="fc-sb-chev" />
      <Icon name="trail" />
      <span>{'Decisions'}</span>
    </button>
    {open ? [notice, lazyTrailBody(trail, workstream, listId)] : null}
  </div>
}

export function TrailStrip({ workstream, trail, open, onToggle, lazy = false }: { workstream: string | null | undefined; trail: SidebarTrail | null | undefined; open: boolean; onToggle: () => void; lazy?: boolean }) {
  if (!trail) return null
  if (lazy) return <LazyTrailStrip workstream={workstream} trail={trail} open={open} onToggle={onToggle} />
  if (trail.status !== 'ready') return trailStripPlaceholder(trail)
  const ds = trail.byWorkstream.get(workstream || '') || []
  if (!ds.length) return null
  return populatedTrailStrip(ds, workstream, open, onToggle)
}

function populatedTrailStrip(ds: readonly TrailDecision[], workstream: string | null | undefined, open: boolean, onToggle: () => void, notice: ReactNode = null) {
  const listId = trailListId(workstream)
  const bad = ds.filter(d => resultTone(d.result) === 'bad' && !d.is_superseded)
  const phases = trailPhaseSummary(ds)
  return <div className="fc-sb-trail" data-workstream={workstream || ''}>
    <button key="toggle" type="button" className="fc-sb-trail-toggle" data-action="toggle-trail" aria-expanded={ariaBool(open)} aria-controls={listId} onClick={onToggle}>
      <Icon name="chev" className="fc-sb-chev" />
      <Icon name="trail" />
      <span><span className="fc-sb-mono">{String(ds.length)}</span>{ds.length === 1 ? ' decision' : ' decisions'}</span>
      <span className="fc-sb-trail-phases">{phases}</span>
      {trailBadFlag(bad)}
    </button>
    {open ? [notice, trailStripList(ds, workstream, listId)] : null}
  </div>
}

export function CardDecisions({ card, trail }: { card: Pick<Card, 'id'>; trail: SidebarTrail | null | undefined }) {
  const ds = trail?.status === 'ready' ? trail.byCard.get(card.id) || [] : []
  let value
  if (!trail || trail.status === 'loading') value = <span className="fc-sb-trail-none">{'Loading…'}</span>
  else if (trail.status === 'error') value = <span className="fc-sb-trail-none">{'Unavailable'}</span>
  else if (!ds.length) value = <span className="fc-sb-trail-none">{'None recorded'}</span>
  else {
    value = <ul className="fc-sb-trail-list" aria-label="Decisions for this card, newest first">
      {ds.map(d => <TrailItem key={d.id} d={d} why={true} hideCard={true} />)}
    </ul>
  }
  return [
    <dt key="decisions-t" className="fc-sb-full fc-sb-trail-dt">
      {'Decisions'}
      {trail?.status === 'ready' ? <span key="n" className="fc-sb-mono">{` · ${ds.length}`}</span> : null}
    </dt>,
    <dd key="decisions-d" className="fc-sb-full fc-sb-trail-dd" data-field="decisions">{value}</dd>
  ]
}
