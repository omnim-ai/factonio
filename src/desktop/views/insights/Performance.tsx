import type { ChangeEvent, KeyboardEvent } from 'react'
import { useEffect, useRef, useState } from '../../api/runtime'
import type { InsightsBucket, InsightsPerformance, InsightsPerformancePoint } from '../../types/api.generated'
import { Inspect, useFocusOn } from './Inspect'
import type { DetailApi, DetailSource } from './Inspect'
import type { Grain, MetricRow, PerfSection, PlotScale, Trace } from './perf'
import {
  PLOT, bucketX, changeText, countText, daysIn, grainOf, periodLabel, perfValue, plotScale, plotTop, rowsOf, tickIndexes,
  tickLabel, tracePath, tracePoints,
} from './perf'

/** The worker-only narrowing: `''` is every served choice. */
export interface PerfFilters { readonly phase: string; readonly route: string }

export interface PerformanceProps {
  /** The request scope: a selection belongs to it and drops when it changes. */
  readonly scope: string
  readonly perf: InsightsPerformance
  readonly buckets: readonly InsightsBucket[]
  readonly nowMs: number
  readonly filters: PerfFilters
  readonly onFilters: (next: PerfFilters) => void
  /** Open the hourly view of one UTC day (`YYYY-MM-DD`), saving the selection it was opened from for Back; absent while
   * already hourly. */
  readonly onZoom: ((day: string, origin: SavedSelection | null) => void) | null
  /** The selection Back just restored (saved by `onZoom`), taken once; absent or null otherwise. */
  readonly restore?: Restore | null
  /** The UTC day of the hourly view (its Back lives with the page scope), or null when not zoomed. */
  readonly day: string | null
  /** Bucket details (`v2_insights_detail`), or null when this backend serves none: selection then only marks a period. */
  readonly detail: DetailApi | null
}

const GRAIN_TEXT: Readonly<Record<Grain, string>> = { hourly: 'Hourly', daily: 'Daily', wide: 'Multi-day buckets' }

function Key({ trace, label }: { trace: Trace; label: string }) {
  return <span className="fc2-ins-key">
    <svg key="s" className="fc2-ins-trace" data-trace={trace} viewBox="0 0 24 8" width={24} height={8} aria-hidden="true">
      <path key="l" className="fc2-ins-tline" d="M0,4H24" />
      <path key="d" className="fc2-ins-tdot" d="M12,4h0" />
    </svg>
    {label}
  </span>
}

function Legend() {
  return <p className="fc2-ins-legend">
    <Key key="m" trace="median" label="Median" />
    <Key key="p" trace="p90" label="P90" />
    <span key="g" className="fc2-ins-key">
      <svg key="s" viewBox="0 0 24 8" width={24} height={8} aria-hidden="true"><path className="fc2-ins-gap" d="M2,6H22" /></svg>
      {'No samples'}
    </span>
  </p>
}

function Period({ grain, day, zoomable }: { grain: Grain; day: string | null; zoomable: boolean }) {
  return <p className="fc2-help fc2-ins-period" data-field="period">
    {`${GRAIN_TEXT[grain]}${day === null ? '' : ` · ${day}`} · UTC · Median change against the previous period. Select a point to compare its samples${zoomable ? ' or view it hourly' : ''}.`}
  </p>
}

interface ChoiceProps { readonly name: string; readonly label: string; readonly all: string | null; readonly value: string; readonly choices: readonly string[]; readonly onChange: (v: string) => void }

/** A served-choices select; `all` (when given) is the `''` option, every served choice. */
function Choice({ name, label, all, value, choices, onChange }: ChoiceProps) {
  return <select className="fc2-in" name={name} aria-label={label} value={value} onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange(String(e.target.value))}>
    {all === null ? null : <option key="" value="">{all}</option>}
    {choices.map(c => <option key={c} value={c}>{c}</option>)}
  </select>
}

function Marks({ points, trace, top, active }: { points: readonly InsightsPerformancePoint[]; trace: Trace; top: number; active: number | null }) {
  const at = tracePoints(points, trace, top)
  return <g className="fc2-ins-trace" data-trace={trace}>
    <path key="l" className="fc2-ins-tline" d={tracePath(at)} />
    {at.map((p, i) => (p === null ? null : <path key={String(i)} className="fc2-ins-tdot" data-active={i === active ? 'true' : undefined} d={`M${p[0]},${p[1]}h0`} />))}
  </g>
}

/** Arrow keys, Home and End move the selected period (shared by every plot); Escape closes it. */
function stepKey(key: string, sel: number | null, n: number): number | null {
  const last = n - 1
  if (key === 'Home') return 0
  if (key === 'End') return last
  if (key === 'ArrowLeft' || key === 'ArrowDown') return sel === null ? last : Math.max(0, sel - 1)
  if (key === 'ArrowRight' || key === 'ArrowUp') return sel === null ? last : Math.min(last, sel + 1)
  return null
}

interface PlotProps {
  readonly row: MetricRow
  readonly buckets: readonly InsightsBucket[]
  readonly sel: number | null
  readonly onSelect: (i: number, metric: string, from: Origin) => void
  readonly onClose: () => void
  /** Focus the plot each time this changes (the comparison it opened closed). */
  readonly refocus: (target: string) => number | null
}

/** Period `i`'s readout: its UTC label and served values in the metric's unit. */
interface Readout { readonly i: number; readonly head: string; readonly body: string }

/** The readout of period `i`, or null when there is no such period. */
function readout(row: MetricRow, buckets: readonly InsightsBucket[], i: number | null): Readout | null {
  const p = i === null ? undefined : row.series.points[i]
  const b = i === null ? undefined : buckets[i]
  if (i === null || p === undefined || b === undefined) return null
  const unit = row.series.unit
  return { i, head: periodLabel(b), body: p.count === 0 ? 'no samples' : `median ${perfValue(unit, p.median)}, P90 ${perfValue(unit, p.p90)}, ${p.count} samples` }
}

/** The slider's `aria-valuetext`: the same words the visible readout shows. */
const valueText = (r: Readout | null) => (r === null ? 'No period selected' : `${r.head}: ${r.body}`)

const pct = (v: number, of: number) => `${((v / of) * 100).toFixed(2)}%`

/** The y scale labels beside the plot (HTML, so they never stretch), each at its gridline's height. */
function Scale({ scale }: { scale: PlotScale }) {
  return <div className="fc2-ins-scale" aria-hidden="true">
    {scale.ticks.map((t, i) => <span key={String(i)} data-tick={i} style={{ top: pct(t.y, PLOT.H) }}>
      {t.label}{t.unit === '' ? null : <span key="u" className="fc2-ins-scale-u">{t.unit}</span>}
    </span>)}
  </div>
}

/** The shown period's readout beside its dots: right of them in the left half of the plot, left of them in the right. */
function Tip({ r, n }: { r: Readout; n: number }) {
  const x = bucketX(r.i, n)
  const side = x < PLOT.W / 2 ? 'right' : 'left'
  const [edge, room] = side === 'right' ? ['left', pct(x, PLOT.W)] : ['right', pct(PLOT.W - x, PLOT.W)]
  const style = { [edge]: `calc(${room} + 14px)`, maxWidth: `calc(100% - ${room} - 14px)` }
  return <div className="fc2-ins-tip" data-side={side} data-index={r.i} aria-hidden="true" style={style}>
    <span key="h" className="fc2-ins-tip-h">{r.head}</span>
    <span key="b">{r.body}</span>
  </div>
}

interface SvgProps extends PlotProps {
  readonly svgRef: ReturnType<typeof useFocusOn<SVGSVGElement>>
  readonly scale: PlotScale
  readonly hover: number | null
  readonly onHover: (i: number | null) => void
}

function PlotSvg(props: SvgProps) {
  const { row, sel, hover, scale, onClose, onHover } = props
  const points = row.series.points
  const n = points.length
  const onSelect = (i: number) => props.onSelect(i, row.view.id, 'plot')
  const onKeyDown = (e: KeyboardEvent) => {
    const next = stepKey(e.key, sel, n)
    if (next !== null) { e.preventDefault(); onSelect(next) }
    if (e.key === 'Escape' && sel !== null) { e.preventDefault(); onClose() }
  }
  const slot = PLOT.W / n
  const band = (cls: string, i: number | null) => (i === null ? null : <rect key={cls} className={cls} x={i * slot} y={0} width={slot} height={PLOT.H} />)
  return <svg ref={props.svgRef} className="fc2-ins-plot" viewBox={`0 0 ${PLOT.W} ${PLOT.H}`} preserveAspectRatio="none" role="slider" tabIndex={0} data-points={n}
    aria-label={`${row.view.label} per period`} aria-valuemin={0} aria-valuemax={n - 1} aria-valuenow={sel ?? undefined} aria-valuetext={valueText(readout(row, props.buckets, sel))}
    onKeyDown={onKeyDown} onPointerLeave={() => onHover(null)}>
    {scale.ticks.map((t, i) => <line key={`t${i}`} className={t.value === 0 ? 'fc2-ins-base' : 'fc2-ins-grid'} data-tick={i} x1={0} x2={PLOT.W} y1={t.y} y2={t.y} />)}
    {band('fc2-ins-selband', sel)}
    {band('fc2-ins-hoverband', hover)}
    {points.map((p, i) => (p.count === 0 ? <path key={`g${i}`} className="fc2-ins-gap" data-gap={i} d={`M${(i * slot + 2).toFixed(1)},${PLOT.H - 2}H${((i + 1) * slot - 2).toFixed(1)}`} /> : null))}
    <Marks key="p" points={points} trace="p90" top={scale.top} active={hover ?? sel} />
    <Marks key="m" points={points} trace="median" top={scale.top} active={hover ?? sel} />
    {points.map((_, i) => <rect key={`h${i}`} className="fc2-ins-hit" data-index={i} x={i * slot} y={0} width={slot} height={PLOT.H}
      onClick={() => onSelect(i)} onPointerEnter={() => onHover(i)} />)}
  </svg>
}

/** One metric's plot: its own y scale, and the readout of the hovered period, else of the selected one. Hover never
 * selects; pointer leave restores the selected period's readout. */
function Plot(props: PlotProps) {
  const { row, sel } = props
  const ref = useFocusOn<SVGSVGElement>(props.refocus(`plot:${row.view.id}`))
  const [hovered, setHover] = useState<number | null>(null)
  const scale = plotScale(row.series.unit, row.series.points)
  if (scale === null) return <p className="fc2-help fc2-ins-none" data-field="none">{row.series.state === 'unavailable' ? 'Unavailable: these measurements could not be read.' : 'No measured samples in this range.'}</p>
  // A refresh with fewer periods drops a hover past the end.
  const hover = hovered !== null && hovered < row.series.points.length ? hovered : null
  const shown = readout(row, props.buckets, hover ?? sel)
  return [
    <Scale key="s" scale={scale} />,
    <div key="b" className="fc2-ins-pbox">
      <PlotSvg key="p" {...props} svgRef={ref} scale={scale} hover={hover} onHover={setHover} />
      {shown === null ? null : <Tip key="t" r={shown} n={row.series.points.length} />}
    </div>,
  ]
}

function Axis({ buckets }: { buckets: readonly InsightsBucket[] }) {
  const n = buckets.length
  const grain = grainOf(buckets[0])
  return <div className="fc2-ins-axis" aria-hidden="true">
    {tickIndexes(n).map(i => <span key={String(i)} data-edge={i === 0 ? 'start' : i === n - 1 ? 'end' : undefined}
      style={{ left: pct(bucketX(i, n), PLOT.W) }}>{tickLabel((buckets[i] as InsightsBucket).start_ms, grain)}</span>)}
  </div>
}

const STATE_NOTE: Readonly<Record<string, string>> = {
  partial: 'Partial: some samples lack this measurement and are left out.',
  unavailable: 'Unavailable: these measurements could not be read.',
}

function Row({ row, section, ...plot }: PlotProps & { section: PerfSection }) {
  const { view, series } = row
  const id = `fc2-ins-perf-${view.id}`
  const note = series.state === 'partial' && series.count > 0 ? STATE_NOTE['partial'] : null
  return <article className="fc2-ins-prow" data-metric={view.id} data-state={series.state} aria-labelledby={id}>
    <div key="s" className="fc2-ins-pstat">
      <h5 key="h" id={id} className="fc2-ins-tile-h">{view.label}</h5>
      <p key="v" className="fc2-ins-pval">
        <span key="m" data-field="median">{perfValue(series.unit, series.median)}</span>
        <span key="p" className="fc2-ins-p90" data-field="p90">{`P90 ${perfValue(series.unit, series.p90)}`}</span>
      </p>
      <p key="c" className="fc2-help" data-field="summary">{`${countText(section, series.count)} · ${changeText(series.change_pct)}`}</p>
      <p key="d" className="fc2-help fc2-ins-def">{view.help}</p>
      {note === null ? null : <p key="n" className="fc2-help" data-field="state">{note}</p>}
    </div>
    <div key="p" className="fc2-ins-pplot">
      <Plot key="p" row={row} {...plot} />
      {plotTop(series.points) === null ? null : <Axis key="a" buckets={plot.buckets} />}
    </div>
  </article>
}

/** Where a selection was made: its comparison's Close returns focus there. */
type Origin = 'plot' | 'table'

interface ZoomProps {
  readonly bucket: InsightsBucket
  readonly nowMs: number
  readonly onZoom: ((day: string) => void) | null
}

/** The hourly view of the selected day (or, from a wider bucket, of one of its days). */
function ZoomPick({ bucket, nowMs, onZoom }: ZoomProps) {
  const grain = grainOf(bucket)
  const days = onZoom === null || grain === 'hourly' ? [] : daysIn(bucket, nowMs)
  const [day, setDay] = useState('')
  const chosen = days.includes(day) ? day : (days[0] ?? '')
  return [
    days.length > 1 ? <Choice key="d" name="day" label="Day to view hourly" all={null} value={chosen} choices={days} onChange={setDay} /> : null,
    onZoom === null || chosen === '' ? null
      : <button key="z" type="button" className="fc2-btn fc2-btn--sm" data-action="view-hourly" onClick={() => onZoom(chosen)}>{'View hourly'}</button>,
  ]
}

const cell = (row: MetricRow, i: number, field: 'median' | 'p90') => perfValue(row.series.unit, row.series.points[i]?.[field])

interface TableProps {
  readonly rows: readonly MetricRow[]
  readonly buckets: readonly InsightsBucket[]
  readonly onSelect: PlotProps['onSelect']
  readonly refocus: PlotProps['refocus']
}

/** A period's median in the table: the button that selects that point (focused again when its comparison closes). */
function MedianCell({ row, i, label, onSelect, refocus }: Omit<TableProps, 'rows' | 'buckets'> & { row: MetricRow; i: number; label: string }) {
  const ref = useFocusOn<HTMLButtonElement>(refocus(`cell:${row.view.id}:${i}`))
  return <button ref={ref} type="button" className="fc2-btn fc2-btn--sm fc2-btn--ghost fc2-ins-cell" data-action="inspect" aria-label={`Compare ${row.view.label}, ${label}`}
    onClick={() => onSelect(i, row.view.id, 'table')}>{cell(row, i, 'median')}</button>
}

function PerfTable({ rows, buckets, ...act }: TableProps) {
  return <table className="fc2-ins-table" data-table="performance">
    <caption key="c" className="fc2-sr-only">{'Performance per UTC period: median, P90 and sample count of each measurement; select a median to compare its samples'}</caption>
    <thead key="h">
      <tr key="1"><th key="p" scope="col" rowSpan={2}>{'Period (UTC)'}</th>{rows.map(r => <th key={r.view.id} scope="colgroup" colSpan={3}>{r.view.label}</th>)}</tr>
      <tr key="2">{rows.flatMap(r => [['m', 'Median'], ['9', 'P90'], ['n', 'Samples']].map(([k, t]) => <th key={`${r.view.id}${k}`} scope="col" className="fc2-num">{t}</th>))}</tr>
    </thead>
    <tbody key="b">
      {buckets.map((b, i) => <tr key={String(b.start_ms)}>
        <th key="p" scope="row">{periodLabel(b)}</th>
        {rows.flatMap(r => [
          <td key={`${r.view.id}m`} className="fc2-num"><MedianCell row={r} i={i} label={periodLabel(b)} {...act} /></td>,
          <td key={`${r.view.id}9`} className="fc2-num">{cell(r, i, 'p90')}</td>,
          <td key={`${r.view.id}n`} className="fc2-num">{String(r.series.points[i]?.count ?? '—')}</td>,
        ])}
      </tr>)}
    </tbody>
  </table>
}

function TableToggle(props: TableProps) {
  const [open, setOpen] = useState(false)
  return <div className="fc2-ins-sec">
    <button key="b" type="button" className="fc2-btn fc2-btn--sm" data-action="toggle-perf-table" aria-expanded={open ? 'true' : 'false'} aria-controls="fc2-ins-perf-table" onClick={() => setOpen(o => !o)}>
      {open ? 'Hide the performance table' : 'Show the performance table'}
    </button>
    <div key="t" id="fc2-ins-perf-table" role="region" aria-label="Performance table" tabIndex={open ? 0 : undefined} hidden={!open}>{open ? <PerfTable {...props} /> : null}</div>
  </div>
}

function WorkerHead({ perf, filters, onFilters }: Pick<PerformanceProps, 'perf' | 'filters' | 'onFilters'>) {
  return <div className="fc2-ins-pgroup-head">
    <h4 key="h" className="fc2-ins-h">{'Worker runs'}</h4>
    <Choice key="p" name="phase" label="Worker phase" all="All phases" value={filters.phase} choices={perf.phases} onChange={phase => onFilters({ ...filters, phase })} />
    <Choice key="r" name="route" label="Worker route" all="All routes" value={filters.route} choices={perf.routes} onChange={route => onFilters({ ...filters, route })} />
  </div>
}

/** The selected point: its period (by `start_ms`), the metric whose comparison is open, where it was made and a sequence. */
interface Sel { readonly scope: string; readonly start: number; readonly metric: string; readonly from: Origin; readonly n: number }
/** A selection saved by View hourly; only Back hands it back (as `restore`). */
export type SavedSelection = Sel
export interface Restore { readonly sel: SavedSelection; readonly taken: () => void }

/** The point selection of one scope and period, and where its Close returns focus. Any scope change (even into or out of
 * the hourly view), or a refresh whose buckets no longer hold the selected period, clears it, so it never reopens nor
 * moves to another period. Only `restore` (Back) reinstates a saved selection, and only in the scope it was made in. */
function useSelection(scope: string, buckets: readonly InsightsBucket[], restore: Restore | null) {
  const [sel, setSel] = useState<Sel | null>(null)
  const [back, setBack] = useState<{ readonly target: string; readonly n: number } | null>(null)
  const seqRef = useRef(0)
  // One focus return per Close: once its target took focus, a later (re)mounted plot or table cell never takes it again.
  useEffect(() => { if (back !== null) setBack(null) }, [back])
  useEffect(() => {
    if (restore === null) return
    restore.taken()
    if (restore.sel.scope === scope) setSel(restore.sel)
  }, [restore, scope])
  const i = sel === null || sel.scope !== scope ? -1 : buckets.findIndex(b => b.start_ms === sel.start)
  const at = sel !== null && i >= 0 ? { ...sel, i } : null
  const drop = sel !== null && at === null
  useEffect(() => { if (drop) setSel(null) }, [drop])
  return {
    at,
    saved: (): SavedSelection | null => sel,
    select: (j: number, metric: string, from: Origin) => {
      const b = buckets[j]
      if (b !== undefined) setSel({ scope, start: b.start_ms, metric, from, n: ++seqRef.current })
    },
    close: () => {
      if (at !== null) setBack({ target: at.from === 'plot' ? `plot:${at.metric}` : `cell:${at.metric}:${at.i}`, n: ++seqRef.current })
      setSel(null)
    },
    refocus: (target: string) => (back !== null && back.target === target ? back.n : null),
  }
}
type Selection = ReturnType<typeof useSelection>

const unitsOf = (perf: InsightsPerformance): Record<string, string> => Object.fromEntries(perf.series.map(s => [s.metric, s.unit]))

interface GroupProps extends Pick<PerformanceProps, 'buckets' | 'nowMs'> {
  readonly onZoom: ZoomProps['onZoom']
  readonly rows: readonly MetricRow[]
  readonly section: PerfSection
  readonly selection: Selection
  readonly source: DetailSource | null
}

/** The rows of one section, the selected metric's inline comparison right under its row. */
function rowsWithDetail({ rows, section, selection, source, buckets, nowMs, onZoom }: GroupProps) {
  const at = selection.at
  const plot = { buckets, sel: at?.i ?? null, onSelect: selection.select, onClose: selection.close, refocus: selection.refocus }
  return rows.flatMap(row => [
    <Row key={row.view.id} row={row} section={section} {...plot} />,
    at === null || at.metric !== row.view.id ? null
      : <Inspect key={`${row.view.id}-detail`} view={row.view} section={section} bucket={buckets[at.i] as InsightsBucket} source={source}
        focusToken={at.from === 'table' ? at.n : null} zoom={<ZoomPick bucket={buckets[at.i] as InsightsBucket} nowMs={nowMs} onZoom={onZoom} />} onClose={selection.close} />,
  ])
}

/** Performance (served `performance`): aligned worker-run and Verification plots over the page's buckets; selecting a
 * point marks its period in every plot and opens that metric's comparison inline. */
export function Performance(props: PerformanceProps) {
  const { perf, buckets, detail } = props
  const selection = useSelection(props.scope, buckets, props.restore ?? null)
  const zoomTo = props.onZoom
  const onZoom = zoomTo === null ? null : (day: string) => zoomTo(day, selection.saved())
  const source: DetailSource | null = detail === null ? null : { ...detail, snapshot: perf.snapshot, units: unitsOf(perf) }
  const group = { selection, source, buckets, nowMs: props.nowMs, onZoom }
  const workers = rowsOf(perf, 'workers')
  const checks = rowsOf(perf, 'checks')
  return <section className="fc2-ins-perf" aria-labelledby="fc2-ins-perf-h" data-grain={grainOf(buckets[0])}>
    <div key="h" className="fc2-ins-pgroup-head"><h3 key="h" id="fc2-ins-perf-h" className="fc2-ins-h">{'Performance'}</h3><Legend key="l" /></div>
    <Period key="p" grain={grainOf(buckets[0])} day={props.day} zoomable={props.onZoom !== null} />
    <div key="w" className="fc2-ins-pgroup" data-section="workers">
      <WorkerHead key="h" perf={perf} filters={props.filters} onFilters={props.onFilters} />
      {rowsWithDetail({ ...group, rows: workers, section: 'workers' })}
    </div>
    {checks.length === 0 ? null : <div key="c" className="fc2-ins-pgroup" data-section="checks">
      <div key="h" className="fc2-ins-pgroup-head"><h4 key="h" className="fc2-ins-h">{'Verification'}</h4><span key="s" className="fc2-help">{'Successful Mechanical Verification receipts'}</span></div>
      {rowsWithDetail({ ...group, rows: checks, section: 'checks' })}
      <p key="n" className="fc2-help" data-field="formal-note">{'Formal hook time is part of the Mechanical wall time, never added to it.'}</p>
    </div>}
    <TableToggle key="t" rows={[...workers, ...checks]} buckets={buckets} onSelect={selection.select} refocus={selection.refocus} />
  </section>
}
