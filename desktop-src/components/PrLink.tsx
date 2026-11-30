import type { PluginContext } from '@hermes/plugin-sdk'
import type { MouseEvent, ReactNode } from 'react'
import { openExternalUrl } from '../api/host'
import { safePrUrl } from '../pure/barrier'
import { BADGED_MODES, MODE_GLYPH, MODE_TITLE, PHASE_LABEL } from '../pure/constants'
import { PANEL_GLYPH } from '../pure/panels'
import { Icon, SbIcon, Spinner } from './Icons'

/** One verify-panel lane as rendered on a vendor chip. */
export interface VendorLane {
  vendor?: string | null
  model?: string | null
  phase?: string | null | undefined
  verdict?: string | null
  bucket?: string | null
}

export function VendorChip({ lane, mixed }: { lane: VendorLane; mixed: boolean }) {
  const verdict = lane.bucket || 'pending'
  return <span className="fc-sb-vendor" data-verdict={verdict} title={`${PHASE_LABEL[String(lane.phase)] || lane.phase || 'lane'} · ${lane.model}: ${lane.verdict || 'running'}`}>
    <Icon name={PANEL_GLYPH[verdict]} size={10} />
    {mixed ? `${lane.vendor} · ${PHASE_LABEL[String(lane.phase)] || lane.phase}` : lane.vendor}
  </span>
}

/** Workstream mode badge input (`workstreamMode`). */
export interface ModeBadge {
  kind?: string | null
  reportExists?: boolean | null
}

export function ModePill({ mode, suffix }: { mode: ModeBadge | null | undefined; suffix?: boolean }) {
  const kind = mode?.kind
  if (!kind || !BADGED_MODES.has(kind)) return null
  const ro = suffix && kind === 'investigate'
  return <span className="fc-sb-mode" data-mode={kind} title={MODE_TITLE[kind]}>
    <Icon key="i" name={MODE_GLYPH[kind]} size={10} />
    {kind}
    {ro ? <span key="ro" className="fc-sb-mode-ro">{' · read-only'}</span> : null}
  </span>
}

export function ReportIndicator({ mode, onOpen }: { mode: ModeBadge; onOpen?: (() => void) | null }) {
  const ready = !!mode.reportExists
  if (ready && onOpen) {
    return <button type="button" className="fc-sb-report fc-sb-report-btn" data-ready="true" data-action="open-report" aria-haspopup="dialog" title="Open investigation.md (read-only)" onClick={(e: MouseEvent<HTMLButtonElement>) => {
        e?.stopPropagation?.()
        onOpen()
      }}>
      <Icon key="i" name="doc" size={10} />
      {'report ready'}
      <Icon key="c" name="chev" size={9} />
    </button>
  }
  return <span className="fc-sb-report" data-ready={String(ready)} title={ready ? 'investigation.md ready' : 'investigation.md not written yet'}>
    <Icon key="i" name={ready ? 'check' : 'queued'} size={10} />
    {ready ? 'report ready' : 'report pending'}
  </span>
}

/** `data-*` attributes spread onto a rendered element. */
export type DataAttrs = Readonly<Record<string, string | null | undefined>>

export function PrLink({ ctx, pr, className, title, data, children }: { ctx: PluginContext; pr: { url?: string | null } | null | undefined; className: string; title?: string; data?: DataAttrs; children?: ReactNode }) {
  const url = safePrUrl(pr)
  if (!url) return null
  return <a {...data} className={className} href={url} target="_blank" rel="noopener noreferrer" title={title} data-action="open-pr" onClick={(e: MouseEvent<HTMLAnchorElement>) => {
      e?.stopPropagation?.()
      e?.preventDefault?.()
      openExternalUrl(ctx, url)
    }}>
    {children}
  </a>
}

export const sep = (k: string) => <span key={k} className="fc-sb-sep" aria-hidden="true">{'·'}</span>

/** One PR chip in the Initiative header (`partitionWorkstreamUnits` prs). */
export interface PrChipModel {
  number?: number | string | null
  state?: string | null
  words?: string | null
  url?: string | null
}

// Fix-round counts live only in the flow chart's loop pill and the round history, never on chips.
export function PrChip({ ctx, pr }: { ctx: PluginContext; pr: PrChipModel }) {
  const children = [
    pr.state === 'running' ? <Spinner key="s" /> : null,
    <span key="n">{`#${pr.number}`}</span>,
    pr.state === 'merged' ? <SbIcon key="ok" name="merge" label="merged" /> : null,
    pr.state === 'reject' ? <SbIcon key="x" name="x" label="rejected" /> : null
  ]
  const data = { 'data-state': pr.state, 'data-pr': String(pr.number) }
  const title = `PR #${pr.number} · ${pr.words}`
  if (pr.url) return <PrLink ctx={ctx} pr={{ url: pr.url }} className="fc-sb-prchip" title={title} data={data}>{children}</PrLink>
  return <span className="fc-sb-prchip" title={title} {...data}>{children}</span>
}
