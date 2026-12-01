import type { KeyboardEvent, MouseEvent, RefObject } from 'react'
import { useEffect, useRef } from '../../api/runtime'
import { Banner } from '../../components/Banner'
import { Icon } from '../../components/Icons'
import { ModePill } from '../../components/PrLink'
import { BADGED_MODES } from '../../pure/constants'
import type { workstreamMode } from '../../pure/panels'
import type { initiativeBadge } from '../../pure/sidebar'
import type { AttentionSubtitle } from '../../pure/summaries'
import { archiveErrorText } from '../../pure/workstreams'
import type { ApiError } from '../../types/domain'

type HeaderMode = ReturnType<typeof workstreamMode>

/** The workstream fields the header reads. */
export interface HeaderWorkstream {
  tenant: string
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

type HeaderProps = { ws: HeaderWorkstream; open: boolean; bodyId: string; badge: ReturnType<typeof initiativeBadge>; mode: HeaderMode; unitCount: number; onToggle: () => void; archive: ArchiveTrigger | null; displayName?: string | null; subtitle?: AttentionSubtitle | null }

// The raw tenant slug (and repository) stays in the tooltip after a human-readable name.
function headerTitle(ws: HeaderWorkstream, displayName: string | null | undefined) {
  const raw = [ws.tenant || 'Ungrouped', ws.name.repo].filter(Boolean).join(' · ')
  return displayName ? `${displayName} · ${raw}` : raw
}

function headerTags({ open, badge, mode, unitCount }: HeaderProps) {
  const badged = !!mode.kind && BADGED_MODES.has(mode.kind)
  return [
    badged ? <ModePill key="m" mode={mode} /> : null,
    badge && !open ? <span key="b" className="fc-sb-badge" data-tone={badge.tone}>{badge.text}</span> : null,
    unitCount ? <span key="n" className="fc-sb-ws-count" title={`${unitCount} ${unitCount === 1 ? 'unit' : 'units'}`}>{`${unitCount}u`}</span> : null
  ]
}

function headerToggle(p: HeaderProps, subId: string) {
  const { ws, open, displayName } = p
  return <button key="tg" type="button" className="fc-sb-ws-toggle" data-action="toggle-ws" aria-expanded={open ? 'true' : 'false'} aria-controls={p.bodyId} aria-describedby={p.subtitle ? subId : undefined} title={headerTitle(ws, displayName)} onClick={p.onToggle}>
    {[
      <Icon key="c" name="chev" className="fc-sb-chev" />,
      <span key="l" className="fc-sb-ws-label" data-human-name={displayName ? 'true' : undefined}>{displayName || ws.name.slug}</span>,
      ...headerTags(p)
    ]}
  </button>
}

// Chevron, title (the human-readable name when ready; raw slug in the tooltip), a mode tag for
// non-feature workstreams, the unit count (`Nu`), the folded attention badge and the Archive
// trigger (non-running workstreams only); a collapsed workstream needing attention adds one subtitle line.
export function InitiativeHeader(p: HeaderProps) {
  const subId = `${p.bodyId}-attn`
  return [
    <div key="head" className="fc-sb-ws-head">
      {headerToggle(p, subId)}
      {archiveToggleButton(p.archive)}
    </div>,
    ...(p.subtitle ? [<AttentionSubtitleLine key="attn" id={subId} sub={p.subtitle} onToggle={p.onToggle} />] : [])
  ]
}
