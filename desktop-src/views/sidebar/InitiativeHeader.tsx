import type { KeyboardEvent, MouseEvent, RefObject } from 'react'
import { useEffect, useRef } from '../../api/runtime'
import { Banner } from '../../components/Banner'
import { Icon } from '../../components/Icons'
import { ModePill } from '../../components/PrLink'
import type { workstreamMode } from '../../pure/panels'
import type { CollapsedProgress, CollapsedStatus, CollapsedWorkstreamView } from '../../pure/sidebar'
import type { AttentionSubtitle } from '../../pure/summaries'
import { archiveErrorText } from '../../pure/workstreams'
import type { ApiError } from '../../types/domain'

type HeaderMode = ReturnType<typeof workstreamMode>

/** The workstream fields the header reads. */
export interface HeaderWorkstream {
  workstream: string
  state: string
  name: { repo?: string | null; slug: string }
}

export interface ArchiveTrigger {
  open: boolean
  id: string
  ref: RefObject<HTMLButtonElement | null>
  busy: boolean
  onToggle: () => void
}

// Presentational strip: the request, its single-flight guard and its error live in Workstream,
// so dismissing or re-toggling the strip can never orphan or duplicate a pending POST.
export function ArchiveWorkstreamConfirm({ id, count, busy, err, canConfirm, onConfirm, onCancel }: { id: string; count: number; busy: boolean; err: ApiError | null; canConfirm: boolean; onConfirm: () => void; onCancel: () => void }) {
  const cancelRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    try { cancelRef.current?.focus?.() } catch { /* focus is best-effort */ }
  }, [])
  const cancel = () => {
    if (!busy) onCancel()
  }
  const confirm = (e: MouseEvent) => {
    e?.stopPropagation?.()
    if (!busy && canConfirm) onConfirm()
  }
  const onKeyDown = (e: KeyboardEvent) => {
    if (e?.key !== 'Escape') return
    e.preventDefault?.()
    e.stopPropagation?.()
    cancel()
  }
  const cards = `${count} ${count === 1 ? 'card' : 'cards'}`
  return <div className="fc-sb-confirm fc-sb-ws-archive-confirm" id={id} role="group" aria-label="Archive workstream" aria-busy={busy ? 'true' : undefined} data-role="archive-ws-confirm" onClick={(e: MouseEvent) => e?.stopPropagation?.()} onKeyDown={onKeyDown}>
    {err ? <Banner key="e" tone="bad" title="Not archived.">{archiveErrorText(err)}</Banner> : null}
    <p key="q" className="fc-sb-confirm-q">
      <b key="b">{'Archive workstream?'}</b>
      {` Archives ${cards} in this workstream.`}
    </p>
    <div key="n" className="fc-sb-confirm-note">
      <Icon name="archive" size={11} />
      <span>{'Leaves the sidebar; PRs and branches are untouched.'}</span>
    </div>
    <div key="a" className="fc-sb-confirm-a">
      <button type="button" className="fc-sb-btn fc-sb-btn--warn" data-action="archive-ws-confirm" disabled={busy || !canConfirm} onClick={confirm}>
        {busy ? <span key="s" className="fc-spin" aria-hidden="true" /> : null}
        {busy ? 'Archiving…' : 'Archive'}
      </button>
      <button type="button" className="fc-sb-btn" data-action="archive-ws-cancel" ref={cancelRef} disabled={busy} onClick={(e: MouseEvent) => { e?.stopPropagation?.(); cancel() }}>
        {'Cancel'}
      </button>
    </div>
  </div>
}

function archiveToggleButton(archive: ArchiveTrigger | null) {
  return archive
    ? <button key="archive" type="button" className="fc-sb-iconbtn fc-sb-ws-archive" data-action="archive-ws" aria-label="Archive workstream" title="Archive workstream" aria-expanded={archive.open ? 'true' : 'false'} aria-controls={archive.open ? archive.id : undefined} ref={archive.ref} disabled={archive.busy} onClick={(e: MouseEvent) => {
          e?.stopPropagation?.()
          if (!archive.busy) archive.onToggle()
        }}>
      <Icon name="archive" />
    </button>
    : null
}

/** The collapsed one-line attention subtitle under a Workstream or Unit header (clicking it expands). */
export function AttentionSubtitleLine({ id, sub, onToggle }: { id: string; sub: AttentionSubtitle; onToggle: () => void }) {
  return <p key="attn" id={id} className="fc-sb-attn-sub" data-role="attention-subtitle" data-tone={sub.tone} title={sub.text} onClick={(e: MouseEvent) => {
      e?.stopPropagation?.()
      onToggle()
    }}>{sub.text}</p>
}

type HeaderProps = { ws: HeaderWorkstream; open: boolean; bodyId: string; view: CollapsedWorkstreamView; mode: HeaderMode; onToggle: () => void; archive: ArchiveTrigger | null; displayName?: string | null; fallbackName?: string | null; subtitle?: AttentionSubtitle | null }

// The raw workstream slug (and repository) stays in the tooltip after a human-readable name.
function headerTitle(ws: HeaderWorkstream, name: string | null | undefined) {
  const raw = [ws.workstream || 'Ungrouped', ws.name.repo].filter(Boolean).join(' · ')
  return name ? `${name} · ${raw}` : raw
}

function statusBadge({ text, tone }: CollapsedStatus) {
  return <span key="b" className="fc-sb-badge" data-tone={tone}>
    {[tone === 'run' ? <span key="d" className="fc-sb-sdot" aria-hidden="true" /> : null, text]}
  </span>
}

function progressBar(p: CollapsedProgress) {
  return p.barMode === 'segments'
    ? <span key="bar" className="fc-sb-ws-segs" aria-hidden="true">{p.segments.map((s, i) => <span key={i} className="fc-sb-ws-seg" data-tone={s.tone} title={s.label} />)}</span>
    : <span key="bar" className="fc-sb-ws-bar-cont" aria-hidden="true"><span className="fc-sb-ws-bar-fill" style={{ width: `${p.pct}%` }} /></span>
}

function progressGroup(p: CollapsedProgress) {
  return <span key="l" className="fc-sb-ws-prog">
    {[
      progressBar(p),
      <span key="f" className="fc-sb-ws-frac" data-all-done={p.allDone ? 'true' : 'false'} title={`${p.doneUnits} of ${p.totalUnits} ${p.totalUnits === 1 ? 'unit' : 'units'} done`}>
        {[<b key="d">{String(p.doneUnits)}</b>, `/${p.totalUnits}`, <span key="w" className="fc-sb-ws-unit-word">{` ${p.totalUnits === 1 ? 'unit' : 'units'}`}</span>]}
      </span>
    ]}
  </span>
}

// Row 2 (collapsed only): unit progress or framing copy, then the live breakdown and the quiet mode label.
function signalRow({ progress, note }: CollapsedWorkstreamView, mode: HeaderMode) {
  return <span key="r2" className="fc-sb-ws-r2">
    {[
      progress.totalUnits > 0 ? progressGroup(progress) : <span key="l" className="fc-sb-ws-phase-note">{note}</span>,
      <span key="r" className="fc-sb-ws-r2-right">
        {[progress.breakdown ? <span key="k" className="fc-sb-ws-breakdown">{progress.breakdown}</span> : null, <ModePill key="m" mode={mode} quiet />]}
      </span>
    ]}
  </span>
}

// One Home Per Fact: expanded, Row 1 keeps chevron, title and the quiet mode label; collapsed, it adds
// the status badge and Row 2 carries progress and mode.
function headerToggle(p: HeaderProps, subId: string) {
  const { ws, open, displayName } = p
  // A served display_name is the human name; a pre-PR fallback topic only replaces a hidden-topic slug.
  const name = displayName || p.fallbackName
  return <button key="tg" type="button" className="fc-sb-ws-toggle" data-action="toggle-ws" aria-expanded={open ? 'true' : 'false'} aria-controls={p.bodyId} aria-describedby={p.subtitle ? subId : undefined} title={headerTitle(ws, name)} onClick={p.onToggle}>
    {[
      <span key="r1" className="fc-sb-ws-r1">
        {[
          <Icon key="c" name="chev" className="fc-sb-chev" />,
          <span key="l" className="fc-sb-ws-label" data-human-name={displayName ? 'true' : undefined}>{name || ws.name.slug}</span>,
          open ? <ModePill key="m" mode={p.mode} quiet /> : statusBadge(p.view.status)
        ]}
      </span>,
      open ? null : signalRow(p.view, p.mode)
    ]}
  </button>
}

const runningSweep = () => <span key="sweep" className="fc-sb-ws-sweep-wrap" aria-hidden="true"><span className="fc-sb-ws-sweep" /></span>

// Two-Line Signal Header: Row 1 chevron, title (the human-readable name when ready; raw slug in the
// tooltip) and the collapsed status badge; collapsed Row 2 and the running sweep fold away on expand.
// The Archive trigger (non-running workstreams only) and the collapsed attention subtitle stay.
export function InitiativeHeader(p: HeaderProps) {
  const subId = `${p.bodyId}-attn`
  return [
    <div key="head" className="fc-sb-ws-head">
      {headerToggle(p, subId)}
      {archiveToggleButton(p.archive)}
    </div>,
    ...(!p.open && p.view.status.tone === 'run' ? [runningSweep()] : []),
    ...(p.subtitle ? [<AttentionSubtitleLine key="attn" id={subId} sub={p.subtitle} onToggle={p.onToggle} />] : [])
  ]
}
