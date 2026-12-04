import type { PluginContext } from '@hermes/plugin-sdk'
import type { MouseEvent, ReactNode } from 'react'
import { openExternalUrl } from '../api/host'
import { barrierStr, safeHttpsUrl } from '../pure/barrier'
import { BADGED_MODES, MODE_GLYPH, MODE_TITLE, PHASE_LABEL } from '../pure/constants'
import { PANEL_GLYPH } from '../pure/panels'
import { resolveLaneModel } from '../pure/vendor'
import { Icon } from './Icons'

/** One verify-panel lane as rendered on a model chip. */
export interface VendorLane {
  vendor?: string | null
  model?: string | null
  phase?: string | null | undefined
  verdict?: string | null
  bucket?: string | null
}

// The chip shows the lane's short model name; the hover title carries the full `provider/model`.
export function VendorChip({ lane, mixed }: { lane: VendorLane; mixed: boolean }) {
  const { label, full } = resolveLaneModel(lane)
  const verdict = barrierStr(lane.bucket) ?? 'pending'
  const phase = PHASE_LABEL[String(lane.phase)] || barrierStr(lane.phase) || 'lane'
  const verdictWord = barrierStr(lane.verdict) ?? 'running'
  return <span className="fc-sb-vendor" data-verdict={verdict} title={barrierStr(`${phase} · ${full ?? label}: ${verdictWord}`) ?? undefined}>
    <Icon name={PANEL_GLYPH[verdict]} size={10} />
    {barrierStr(mixed ? `${label} · ${phase}` : label) ?? 'unknown'}
  </span>
}

/** Workstream mode badge input (`workstreamMode`). */
export interface ModeBadge {
  mode?: string | null
  reportExists?: boolean | null
}

// `quiet` renders the borderless muted label of the sidebar Workstream header, so the status badge
// owns the badge channel there; the Card drawer keeps the default pill.
export function ModePill({ mode, quiet }: { mode: ModeBadge | null | undefined; quiet?: boolean }) {
  const m = mode?.mode
  if (!m || !BADGED_MODES.has(m)) return null
  const glyph = MODE_GLYPH[m]
  return <span className={quiet ? 'fc-sb-mode fc-sb-mode--quiet' : 'fc-sb-mode'} data-mode={m} title={MODE_TITLE[m]}>
    {glyph ? <Icon key="i" name={glyph} size={10} /> : null}
    {m}
  </span>
}

/** `data-*` attributes spread onto a rendered element. */
export type DataAttrs = Readonly<Record<string, string | null | undefined>>

// A Change link from its forge-provided url; without one (local forge, unregistered repository) the optional
// `plain` label renders as text, never a guessed link.
export function PrLink({ ctx, pr, className, title, data, plain, children }: { ctx: PluginContext; pr: { url?: string | null } | null | undefined; className: string; title?: string; data?: DataAttrs; plain?: ReactNode; children?: ReactNode }) {
  const url = safeHttpsUrl(pr?.url)
  if (!url) return plain ? <span {...data} className={className} data-link="none" title={title}>{plain}</span> : null
  return <a {...data} className={className} href={url} target="_blank" rel="noopener noreferrer" title={title} data-action="open-change" onClick={(e: MouseEvent<HTMLAnchorElement>) => {
      e?.stopPropagation?.()
      e?.preventDefault?.()
      openExternalUrl(ctx, url)
    }}>
    {children}
  </a>
}

