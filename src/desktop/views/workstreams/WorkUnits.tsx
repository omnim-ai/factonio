// The Units of a Workstream's detail in `Work`, from its served `work_view`: those still open, the planned ones as plain text,
// then the settled ones in a counted fold. Membership, order, words and reasons are served; every row is matched by key.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { CiClock } from '../../api/ciRefresh'
import { useFocusWhen } from '../../api/host'
import type { Go as Reveal } from '../../api/host'
import { useEffect, useState } from '../../api/runtime'
import { ciView, compactWord, useManualRefresh } from '../../components/CiEvidence'
import { Disclosure } from '../../components/Disclosure'
import type { GlyphKind } from '../../components/Glyph'
import type { DependencyNodeV2, UnitDetailV2, WorkPlannedV2, WorkUnitRefV2, WorkViewV2, WorkstreamDetailResponse } from '../../types/api.generated'
import { Tone } from '../inbox/text'
import { noUnitsCopy } from '../rail/WorkstreamMenu'
import { unitDomId } from '../work/panes'
import type { Place } from '../work/visits'
import type { Go } from './route'
import { useBlockedReason } from './UnitFacts'
import { ReasonLine, byUnitKey } from './UnitRow'
import type { Named } from './UnitRow'
import { ChangeLink, INVESTIGATE } from './Units'

const CLOCK = { tone: 'muted', kind: 'clock' } as const
const LOOKS: Readonly<Record<string, { readonly tone: string; readonly kind: GlyphKind }>> = {
  needs_you: { tone: 'warn', kind: 'dia' }, attention: { tone: 'bad', kind: 'x' }, running: { tone: 'info', kind: 'running' },
  merged: { tone: 'ok', kind: 'check' }, closed: { tone: 'muted', kind: 'check' },
}

/** The plan row a `Depends on` chip leads to. */
interface Target { readonly n: number; readonly go: Reveal }
interface Shared {
  readonly ctx: PluginContext
  readonly ws: string
  readonly go: Go
  readonly clock: CiClock
  readonly units: ReadonlyMap<string, UnitDetailV2> & Named
  /** The plan's nodes by number, and by the Unit that started each. */
  readonly nodes: ReadonlyMap<number, DependencyNodeV2>
  readonly nodeOf: ReadonlyMap<string, DependencyNodeV2>
  readonly target: Target | null
  readonly onTarget: (n: number) => void
  readonly blockedOf: (entry: WorkUnitRefV2) => string | null
}

function DependsOn({ node, onTarget }: { node: DependencyNodeV2; onTarget: (n: number) => void }) {
  if (node.depends_on.length === 0) return null
  return <span className="fc2-wunit-deps">
    <span key="t">{'Depends on'}</span>
    {node.depends_on.map(n => <button key={String(n)} type="button" className="fc2-dep-chip" data-action="focus-dep" data-dep={n} aria-label={`Go to Unit ${String(n)}`} onClick={() => onTarget(n)}>{String(n)}</button>)}
  </span>
}

const planned = (node: DependencyNodeV2 | undefined): string | null => (node === undefined ? null : `Unit ${String(node.number)}`)
const rowId = (ws: string, node: DependencyNodeV2 | undefined) => (node === undefined ? undefined : `fc2-dep-${ws}-${String(node.number)}`)
const useTarget = ({ target }: Shared, node: DependencyNodeV2 | undefined) => useFocusWhen<HTMLLIElement>(target !== null && target.n === node?.number ? target.go : undefined)

/** A started Unit: its title opens it, from anywhere on the row but a link or a chip. */
function StartedRow({ entry, unit, plan, ...p }: Shared & { entry: WorkUnitRefV2; unit: UnitDetailV2; plan: boolean }) {
  const node = p.nodeOf.get(entry.key)
  const ref = useTarget(p, node)
  const look = LOOKS[unit.activity] ?? CLOCK
  const blocked = p.blockedOf(entry)
  const status = compactWord(unit, ciView(unit, p.clock, useManualRefresh(p.ctx, p.ws, unit)), entry.status_label)
  const place = plan && node === undefined ? 'Outside the plan' : planned(node)
  return <li ref={ref} id={rowId(p.ws, node)} className="fc2-wunit fc2-dep-row" tabIndex={-1} data-unit={entry.key} data-dep={node?.number}>
    <Tone key="g" tone={look.tone} kind={look.kind} />
    <div key="t" className="fc2-wunit-text">
      <button key="o" id={unitDomId(entry.key)} type="button" className="fc2-wunit-open" data-action="open-unit" aria-describedby={`${unitDomId(entry.key)}-s`}
        onClick={() => p.go({ unit: entry.key, stage: null })}>{unit.title}</button>
      <span key="s" id={`${unitDomId(entry.key)}-s`} className="fc2-wunit-sub">{[status, place].filter(Boolean).join(' \u00b7 ')}</span>
      {blocked === null ? null : <span key="b" className="fc2-wunit-sub" data-part="blocked-reason">{blocked}</span>}
      {unit.queue_reason == null ? null : <ReasonLine key="q" ctx={p.ctx} reason={unit.queue_reason} units={p.units} />}
      {node === undefined ? null : <DependsOn key="d" node={node} onTarget={p.onTarget} />}
    </div>
    <span key="c" className="fc2-wunit-change"><ChangeLink ctx={p.ctx} unit={unit} /></span>
  </li>
}

/** A planned entry no Unit started yet: nothing to open. */
function PlannedRow({ entry, ...p }: Shared & { entry: WorkPlannedV2 }) {
  const node = p.nodes.get(entry.number)
  const ref = useTarget(p, node)
  return <li ref={ref} id={rowId(p.ws, node)} className="fc2-wunit fc2-dep-row" tabIndex={-1} data-planned={entry.slug} data-dep={entry.number}>
    <Tone key="g" tone="muted" kind="clock" />
    <div key="t" className="fc2-wunit-text">
      <span key="o" className="fc2-wunit-plain">{entry.title}</span>
      <span key="s" className="fc2-wunit-sub">{`Planned, not started \u00b7 Unit ${String(entry.number)}`}</span>
      {node === undefined ? null : <DependsOn key="d" node={node} onTarget={p.onTarget} />}
    </div>
  </li>
}

const DONE = 'done'

/** Whether the settled Units are shown: as the owner left them here; a Unit just left is, when this visit says nothing else. */
function useDone(place: Place, settled: ReadonlySet<string>): boolean {
  const held = place.fold(DONE)
  const holdsLeft = place.left !== null && settled.has(place.left) && (place.isOver || held === undefined)
  // From here on it is as this visit has it, so what is opened next does not close it.
  useEffect(() => { if (holdsLeft) place.onFold(DONE, true) })
  return holdsLeft || held === true
}

/** The rows of `view`; a chip leads to its row, opening the fold that holds it. */
function Rows({ view, detail, place, ...rest }: Pick<Shared, 'ctx' | 'go' | 'clock'> & { view: WorkViewV2; detail: WorkstreamDetailResponse; place: Place }) {
  const [target, setTarget] = useState<Target | null>(null)
  const blockedOf = useBlockedReason(rest.ctx)
  const plan = detail.dependency_plan?.nodes ?? []
  const nodes = new Map(plan.map(n => [n.number, n]))
  const nodeOf = new Map(plan.flatMap(n => (n.unit_key === null ? [] : [[n.unit_key, n] as const])))
  const units = byUnitKey(detail.units)
  const settled = new Set(view.done.map(u => u.key))
  const onTarget = (n: number) => {
    const key = nodes.get(n)?.unit_key ?? null
    if (key !== null && settled.has(key)) place.onFold(DONE, true)
    setTarget({ n, go: {} })
  }
  const shared: Shared = { ...rest, ws: detail.workstream, units, nodes, nodeOf, target, onTarget, blockedOf }
  const started = (entries: readonly WorkUnitRefV2[]) => entries.flatMap(e => { const unit = units.get(e.key); return unit === undefined ? [] : [<StartedRow key={e.key} {...shared} entry={e} unit={unit} plan={plan.length > 0} />] })
  const open = useDone(place, settled)
  return <>
    <ul key="open" className="fc2-wunits" aria-labelledby="fc2-units-h">{started(view.open)}{view.planned.map(e => <PlannedRow key={`planned:${e.slug}`} {...shared} entry={e} />)}</ul>
    {view.done.length === 0 ? null : <div key="done" className="fc2-wunits-done" data-section="done-units">
      <Disclosure id="fc2-units-done" open={open} onToggle={() => place.onFold(DONE, !open)} summary={<><span key="t" className="fc2-wfold-title">{'Done'}</span><span key="n" className="fc2-wrow-n">{String(view.done.length)}</span></>}>
        <ul className="fc2-wunits" aria-label="Done Units">{started(view.done)}</ul>
      </Disclosure>
    </div>}
  </>
}

export function WorkUnits({ view, detail, ...p }: Pick<Shared, 'ctx' | 'go' | 'clock'> & { view: WorkViewV2; detail: WorkstreamDetailResponse; place: Place }) {
  const none = view.open.length + view.planned.length + view.done.length === 0
  if (none && detail.mode === INVESTIGATE) return null
  return <section className="fc2-sec" aria-labelledby="fc2-units-h" data-section="units">
    <h3 key="h" id="fc2-units-h" className="fc2-sec-head">{'Units'}</h3>
    {none ? <p key="n" className="fc2-help">{noUnitsCopy(detail.framing)}</p> : <Rows key="r" view={view} detail={detail} {...p} />}
  </section>
}
