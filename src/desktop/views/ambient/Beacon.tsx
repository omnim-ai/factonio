import type { PluginContext } from '@hermes/plugin-sdk'
import { useStatusQuery } from '../../api/live'
import { useEffect, useRef, useState } from '../../api/runtime'
import { visible } from '../../api/ciRefresh'
import { REFRESH_WORKSTREAM_MS, hasCapability, parseV2Error, refreshAll } from '../../api/v2'
import { Glyph } from '../../components/Glyph'
import type { AttentionSummaryV2 } from '../../types/api.generated'
import { BeaconPopover } from './BeaconPopover'

export const PREVIEW_MAX = 5

const needPhrase = (n: number) => (n > 0 ? `${n} ${n === 1 ? 'needs' : 'need'} you` : 'Nothing needs you')
const runningPhrase = (n: number) => (n > 0 ? `${n} running` : 'nothing running')

/** "N need(s) you · M running" / "Nothing needs you · nothing running" from the served `/status.attention`. */
export const beaconLabel = (a: Pick<AttentionSummaryV2, 'need_you_count' | 'running_count'>) => `${needPhrase(a.need_you_count)} · ${runningPhrase(a.running_count)}`

/** The tooltip: the two numbers, then up to 5 served preview titles; never "click to open". */
export function beaconTitle(a: AttentionSummaryV2): string {
  const preview = Array.isArray(a.preview) ? a.preview : []
  const titles = preview.slice(0, PREVIEW_MAX).map(p => `• ${p.title}`)
  return [beaconLabel(a), ...titles].join('\n')
}

interface BeaconView { state: string; text: string; title: string; attention: AttentionSummaryV2 | null }

function useBeaconView(ctx: PluginContext): BeaconView {
  const { status } = useStatusQuery(ctx)
  const data = status.data
  const refreshable = hasCapability(data, 'v2_refresh')
  // The served evidence behind every need (a remote base, a Change's lifecycle) expires: keep asking while visible.
  // Keyed on the capability, not the status: a status update must not restart the 60 s.
  useEffect(() => {
    if (!refreshable) return undefined
    const ask = () => refreshAll(ctx, { capabilities: ['v2_refresh'] })
    ask()
    const timer = setInterval(() => { if (visible()) ask() }, REFRESH_WORKSTREAM_MS)
    return () => clearInterval(timer)
  }, [ctx, refreshable])
  if (data === undefined) {
    if (!status.isError) return { state: 'loading', text: 'Factonio', title: 'Loading Factonio status…', attention: null }
    return { state: 'error', text: 'Factonio unavailable', title: `Factonio status unavailable: ${parseV2Error(status.error).message}`, attention: null }
  }
  if (data.warning !== undefined) return { state: 'unavailable', text: 'Totals incomplete', title: data.warning, attention: null }
  if (!hasCapability(data, 'v2_inbox')) {
    return { state: 'unsupported', text: 'Factonio', title: 'The Beacon needs a newer Factonio backend.', attention: null }
  }
  // An advertised `v2_inbox` with no summary: the store could not be read for this snapshot.
  const attention = data.attention
  if (attention === null || typeof attention !== 'object') {
    return { state: 'unavailable', text: 'Factonio', title: 'Factonio counts are temporarily unavailable; retrying.', attention: null }
  }
  const stale = status.isError ? '\nCouldn’t refresh; showing the last known counts.' : ''
  return { state: status.isError ? 'stale' : 'ready', text: beaconLabel(attention), title: `${beaconTitle(attention)}${stale}`, attention }
}

/** The polite announcement: empty on first load, then the new label whenever the counts change. */
function useAnnouncement(label: string | null): string {
  const [seen, setSeen] = useState<string | null>(null)
  const [announce, setAnnounce] = useState('')
  useEffect(() => {
    if (label === null || label === seen) return
    if (seen !== null) setAnnounce(label)
    setSeen(label)
  }, [label, seen])
  return announce
}

function Counts({ attention }: { attention: AttentionSummaryV2 }) {
  return [
    <span key="need" className="fc2-beacon-part">
      {attention.need_you_count > 0 ? <span key="g" className="fc2-tone" data-tone="warn"><Glyph kind="dia" /></span> : null}
      {needPhrase(attention.need_you_count)}
    </span>,
    <span key="sep" className="fc2-sep" aria-hidden="true">{'·'}</span>,
    <span key="run" className="fc2-beacon-part" data-muted={attention.running_count > 0 ? 'false' : 'true'}>
      {attention.running_count > 0 ? <span key="g" className="fc2-tone" data-tone="info"><Glyph kind="running" /></span> : null}
      {runningPhrase(attention.running_count)}
    </span>,
  ]
}

const focusOf = (ref: { current: HTMLElement | null }) => {
  try { ref.current?.focus() } catch { /* focus is best-effort */ }
}

/** Open/close of the global Inbox popover: Escape or a pointer outside closes it and focuses the Beacon again. A
 *  pointer refocuses after the browser's own mousedown focus move, and only when that left focus on nothing. */
function usePopover() {
  const [open, setOpen] = useState(false)
  const button = useRef<HTMLButtonElement | null>(null)
  const wrap = useRef<HTMLSpanElement | null>(null)
  const pop = useRef<HTMLDivElement | null>(null)
  const close = (refocus: boolean) => {
    setOpen(false)
    if (refocus) focusOf(button)
  }
  useEffect(() => {
    if (!open) return undefined
    focusOf(pop)
    const doc = globalThis.document as Partial<Document> | undefined
    const dismiss = () => {
      setOpen(false)
      focusOf(button)
    }
    const onPointer = (e: Event) => {
      if (wrap.current?.contains?.(e.target as Node | null) === true) return
      setOpen(false)
      setTimeout(() => {
        const active = doc?.activeElement
        if (active === undefined || active === null || active === doc?.body) focusOf(button)
      }, 0)
    }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') dismiss() }
    doc?.addEventListener?.('pointerdown', onPointer, true)
    doc?.addEventListener?.('keydown', onKey)
    return () => {
      doc?.removeEventListener?.('pointerdown', onPointer, true)
      doc?.removeEventListener?.('keydown', onKey)
    }
  }, [open])
  return { open, toggle: () => setOpen(o => !o), close, button, wrap, pop }
}

/** The status-bar Beacon: what needs you and what is running; a click opens the global Inbox popover. */
export function Beacon({ ctx }: { ctx: PluginContext }) {
  const v = useBeaconView(ctx)
  const announce = useAnnouncement(v.attention ? v.text : null)
  const p = usePopover()
  return <span ref={p.wrap} className="fc2-beacon-wrap">
    <button key="b" ref={p.button} type="button" className="fc2-beacon" data-state={v.state} title={v.title} aria-label={`Factonio: ${v.text}. Open the global inbox`}
      aria-haspopup="dialog" aria-expanded={p.open ? 'true' : 'false'} aria-controls={p.open ? 'fc2-beacon-pop' : undefined} onClick={p.toggle}>
      {v.attention ? <Counts attention={v.attention} /> : v.text}
    </button>
    <span key="live" className="fc2-sr-only" aria-live="polite">{announce}</span>
    {p.open ? <BeaconPopover key="pop" ctx={ctx} popRef={p.pop} onClose={() => p.close(true)} onNavigate={() => p.close(false)} /> : null}
  </span>
}
