import type { KeyboardEvent, PointerEvent, ReactNode } from 'react'
import { useState } from '../../api/runtime'
import { Icon } from '../../components/Icons'
import { SPARK, fmtShortDate, plural, sparkPath, sparkPoints, sparkX } from '../../pure/formatters'
import { humanizeSnapshotSource } from '../../pure/labels'
import type { TrendSnapshot } from '../../types/domain'

/** A `[lo, hi]` value domain for one sparkline series. */
export type SparkDomain = readonly [number, number]

/** One readout cell: `[label, value, unit?]`. */
export type SparkReadItem = readonly [string, string, string?]

/** Static configuration of one trend sparkline card (`TREND_METRICS`). */
export interface TrendMetric {
  metric: string
  title: string
  a: (s: TrendSnapshot) => number | null
  b?: (s: TrendSnapshot) => number | null
  domains: (as: readonly (number | null)[], bs: readonly (number | null)[]) => readonly [SparkDomain, SparkDomain?]
  upGood: boolean
  area?: boolean
  fmt: (v: number | null) => string
  delta: (d: number) => string
  flat: (d: number) => boolean
  sub?: (s: TrendSnapshot) => string
  /** One legend label per drawn series (primary first); every card has one so the rows align. */
  legend: readonly [string, string?]
  read: (s: TrendSnapshot) => readonly SparkReadItem[]
}

type SparkPoints = ReturnType<typeof sparkPoints>

const SPARK_STEP: Readonly<Record<string, number>> = { ArrowLeft: -1, ArrowRight: 1 }

const EMPTY_SNAPSHOT: TrendSnapshot = {}

const sparkClamp = (i: number, n: number) => Math.max(0, Math.min(n - 1, i))

// The snapshot at `i` (always in range for a rendered card; an empty record otherwise).
const snapAt = (snaps: readonly TrendSnapshot[], i: number) => snaps[i] ?? EMPTY_SNAPSHOT

function sparkSeries(cfg: TrendMetric, snaps: readonly TrendSnapshot[]) {
  const as = snaps.map(cfg.a)
  const bs = cfg.b ? snaps.map(cfg.b) : null
  const [domA, domB] = cfg.domains(as, bs || [])
  const p1 = sparkPoints(as, domA[0], domA[1])
  const p2 = bs ? sparkPoints(bs, (domB || domA)[0], (domB || domA)[1]) : null
  return { as, p1, p2 }
}

// Change vs the first finite snapshot in the window: tone, text and arrow direction.
function sparkDelta(cfg: TrendMetric, finiteA: readonly number[], n: number) {
  if (!(n > 1 && finiteA.length >= 2)) return { tone: 'flat', deltaText: n === 1 ? 'first snapshot' : '—', dir: null }
  const d = Number(finiteA[finiteA.length - 1]) - Number(finiteA[0])
  if (cfg.flat(d)) return { tone: 'flat', deltaText: 'no change', dir: null }
  return { tone: (d > 0) === cfg.upGood ? 'ok' : 'bad', deltaText: `${d > 0 ? '+' : '−'}${cfg.delta(d)}`, dir: d > 0 ? 'up' : 'down' }
}

function sparkSingleBody(p1: SparkPoints, color: string) {
  const first = p1[0]
  const y = first ? first[1] : SPARK.H - SPARK.PB
  return [
    <line key="base" className="fc-spark-base" x1={SPARK.PX} y1={y} x2={SPARK.W - SPARK.PX} y2={y} strokeDasharray="2 3" />,
    first ? <circle key="end" className="fc-spark-end" cx={first[0]} cy={y} r={3.5} style={{ color }} /> : null
  ]
}

function sparkArea(cfg: TrendMetric, p1: SparkPoints, drawn: SparkPoints, base: number) {
  const first = drawn[0]
  const lastPt = drawn[drawn.length - 1]
  if (!cfg.area || drawn.length < 2 || !first || !lastPt) return null
  return <path key="area" className="fc-spark-area" d={`${sparkPath(p1)} L${lastPt[0]},${base} L${first[0]},${base} Z`} />
}

function sparkHoverLayer(p1: SparkPoints, p2: SparkPoints | null, n: number, hover: number | null, color: string) {
  const base = SPARK.H - SPARK.PB
  const idx = hover == null ? null : sparkClamp(hover, n)
  const hot = idx == null ? null : p1[idx]
  const hot2 = idx == null || !p2 ? null : p2[idx]
  const cursorX = idx == null ? 0 : Number(sparkX(idx, n).toFixed(1))
  return <g key="hover" className="fc-spark-hover" visibility={idx == null ? 'hidden' : 'visible'}>
    <line className="fc-spark-cursor" x1={cursorX} y1={SPARK.PT - 2} x2={cursorX} y2={base} />
    {hot ? <circle key="h1" className="fc-spark-hot" cx={hot[0]} cy={hot[1]} r={3.25} style={{ color }} /> : null}
    {hot2 ? <circle key="h2" className="fc-spark-hot" cx={hot2[0]} cy={hot2[1]} r={2.75} style={{ color: 'var(--ui-text-secondary)' }} /> : null}
  </g>
}

function sparkMultiBody(cfg: TrendMetric, p1: SparkPoints, p2: SparkPoints | null, n: number, hover: number | null, color: string) {
  const base = SPARK.H - SPARK.PB
  const drawn = p1.filter(Boolean)
  const lastPt = drawn[drawn.length - 1]
  return [
    <line key="base" className="fc-spark-base" x1={SPARK.PX} y1={base} x2={SPARK.W - SPARK.PX} y2={base} />,
    sparkArea(cfg, p1, drawn, base),
    p2 ? <path key="l2" className="fc-spark-line fc-spark-line--2" d={sparkPath(p2)} /> : null,
    <path key="l1" className="fc-spark-line" d={sparkPath(p1)} />,
    lastPt ? <circle key="end" className="fc-spark-end" cx={lastPt[0]} cy={lastPt[1]} r={2.75} style={{ color }} /> : null,
    sparkHoverLayer(p1, p2, n, hover, color)
  ]
}

// Pointer x -> nearest snapshot index; null when the plot has no measurable box.
function sparkPointerIndex(e: PointerEvent<HTMLDivElement>, n: number) {
  const box = e?.currentTarget?.getBoundingClientRect?.()
  if (!box || !box.width) return null
  const vx = ((e.clientX - box.left) / box.width) * SPARK.W
  return sparkClamp(Math.round(((vx - SPARK.PX) / (SPARK.W - 2 * SPARK.PX)) * (n - 1)), n)
}

// Arrow keys step from the current (or latest) snapshot; Home/End jump; anything else is ignored.
function sparkKeyIndex(key: string, hover: number | null, n: number) {
  if (key in SPARK_STEP) return (hover == null ? n - 1 : hover) + Number(SPARK_STEP[key])
  if (key === 'Home') return 0
  if (key === 'End') return n - 1
  return null
}

function sparkLegend(cfg: TrendMetric) {
  const [primary, secondary] = cfg.legend
  return <div className="fc-spark-legend" aria-hidden="true">
    <span key="a"><i data-s={cfg.metric === 'escape' ? 'warn' : undefined} />{primary}</span>
    {secondary ? <span key="b"><i data-s="2" />{secondary}</span> : null}
  </div>
}

// Idle: a scrub hint (the Trends header already names the latest date). Scrubbing: that
// snapshot's date, humanized source and values.
function sparkReadout(cfg: TrendMetric, r: TrendSnapshot, scrubbing: boolean): ReactNode[] {
  if (!scrubbing) return [<span key="hint" className="fc-spark-hint">{'Hover or use ← → to read a snapshot'}</span>]
  return [
    <span key="d">{fmtShortDate(r.ts)}</span>,
    r.source ? <span key="s" className="fc-trail-pill">{humanizeSnapshotSource(r.source)}</span> : null,
    ...cfg.read(r).map(([k, v, unit], i) => <span key={k || unit || i}>{k ? `${k} ` : null}<b key="v">{v}</b>{unit ? ` ${unit}` : null}</span>)
  ]
}

export function SparkCard({ cfg, snaps }: { cfg: TrendMetric; snaps: readonly TrendSnapshot[] }) {
  const [hover, setHover] = useState<number | null>(null)
  const n = snaps.length
  const { as, p1, p2 } = sparkSeries(cfg, snaps)
  const last = snapAt(snaps, n - 1)
  const finiteA = as.filter((v): v is number => v != null)
  const color = cfg.metric === 'escape' ? 'var(--fc-warn)' : 'var(--ui-accent)'
  const { tone, deltaText, dir } = sparkDelta(cfg, finiteA, n)
  const body = n === 1 ? sparkSingleBody(p1, color) : sparkMultiBody(cfg, p1, p2, n, hover, color)

  const readIdx = hover == null ? n - 1 : sparkClamp(hover, n)
  const label = `${cfg.title}: ${plural(n, 'snapshot', 'snapshots')}, latest ${cfg.fmt(cfg.a(last))}. Use left and right arrow keys to read each snapshot.`
  return <div className="fc-card fc-spark" data-metric={cfg.metric}>
    <div className="fc-k">{cfg.title}</div>
    <div className="fc-spark-top">
      <div className="fc-spark-v">{cfg.fmt(cfg.a(last))}{cfg.sub ? <small>{cfg.sub(last)}</small> : null}</div>
      <span className="fc-spark-delta" data-tone={tone} title="Change vs first snapshot in window">
        {dir ? <Icon name={dir} size={11} /> : null}
        {deltaText}
      </span>
    </div>
    <div className="fc-spark-plot" tabIndex={0} role="group" aria-label={label} onPointerMove={(e: PointerEvent<HTMLDivElement>) => {
          if (n < 2) return
          const i = sparkPointerIndex(e, n)
          if (i != null) setHover(i)
        }} onPointerLeave={(e: PointerEvent<HTMLDivElement>) => {
          if (globalThis.document?.activeElement !== e?.currentTarget) setHover(null)
        }} onFocus={() => setHover(cur => (cur == null ? n - 1 : cur))} onBlur={() => setHover(null)} onKeyDown={(e: KeyboardEvent<HTMLDivElement>) => {
          if (e?.key === 'Escape') {
            e?.currentTarget?.blur?.()
            return
          }
          const next = sparkKeyIndex(e?.key, hover, n)
          if (next == null) return
          e?.preventDefault?.()
          setHover(sparkClamp(next, n))
        }}>
      <svg className="fc-spark-svg" viewBox={`0 0 ${SPARK.W} ${SPARK.H}`} preserveAspectRatio="none" aria-hidden="true" focusable="false">
        {body}
      </svg>
    </div>
    {sparkLegend(cfg)}
    <div className="fc-spark-read" aria-live="polite">
      {sparkReadout(cfg, snapAt(snaps, readIdx), hover != null)}
    </div>
  </div>
}
