import type { PluginContext } from '@hermes/plugin-sdk'
import { revealSidebar } from '../../api/host'
import { useStatusQuery } from '../../api/live'
import { useEffect, useState } from '../../api/runtime'
import { hasCapability, parseV2Error, refreshOnOpen } from '../../api/v2'
import { Glyph } from '../../components/Glyph'
import type { AttentionSummaryV2 } from '../../types/api.generated'

export const PREVIEW_MAX = 5

const needPhrase = (n: number) => (n > 0 ? `${n} ${n === 1 ? 'needs' : 'need'} you` : 'Nothing needs you')
const runningPhrase = (n: number) => (n > 0 ? `${n} running` : 'nothing running')

/** "N need(s) you · M running" / "Nothing needs you · nothing running" from the served `/status.attention`. */
export const beaconLabel = (a: Pick<AttentionSummaryV2, 'need_you_count' | 'running_count'>) => `${needPhrase(a.need_you_count)} · ${runningPhrase(a.running_count)}`

/** The tooltip: the two numbers, then up to 5 served preview titles; never "click to open". */
export function beaconTitle(a: AttentionSummaryV2): string {
  const titles = a.preview.slice(0, PREVIEW_MAX).map(p => `• ${p.title}`)
  return [beaconLabel(a), ...titles].join('\n')
}

interface BeaconView { state: string; text: string; title: string; attention: AttentionSummaryV2 | null }

function useBeaconView(ctx: PluginContext): BeaconView {
  const { status } = useStatusQuery(ctx)
  const data = status.data
  useEffect(() => { refreshOnOpen(ctx, data) }, [ctx, data])
  const attention = data?.attention ?? null
  if (data === undefined) {
    if (!status.isError) return { state: 'loading', text: 'Factonio', title: 'Loading Factonio status…', attention: null }
    return { state: 'error', text: 'Factonio unavailable', title: `Factonio status unavailable: ${parseV2Error(status.error).message}`, attention: null }
  }
  if (attention === null || !hasCapability(data, 'v2_inbox')) {
    return { state: 'unsupported', text: 'Factonio', title: 'The Beacon needs a newer Factonio backend.', attention: null }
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
      {attention.running_count > 0 ? <span key="g" className="fc2-tone" data-tone="info"><Glyph kind="rs" /></span> : null}
      {runningPhrase(attention.running_count)}
    </span>,
  ]
}

/** The status-bar Beacon: what needs you and what is running; a click reveals the Factonio rail. */
export function Beacon({ ctx }: { ctx: PluginContext }) {
  const v = useBeaconView(ctx)
  const announce = useAnnouncement(v.attention ? v.text : null)
  return <span className="fc2-beacon-wrap">
    <button key="b" type="button" className="fc2-beacon" data-state={v.state} title={v.title} aria-label={`Factonio: ${v.text}. Show Factonio sidebar`} onClick={revealSidebar}>
      {v.attention ? <Counts attention={v.attention} /> : v.text}
    </button>
    <span key="live" className="fc2-sr-only" aria-live="polite">{announce}</span>
  </span>
}
