// The selected workstream's `Units` in the Inspector (`GET /v2/workstreams/{ws}`). With a served `dependency_plan`: a
// table in plan order (number, title, Change, state, direct parents), then `Outside the plan`; without one, the unit
// list. Display only: every number, key, title and sentence is served; chips focus rows locally.
import type { PluginContext } from '@hermes/plugin-sdk'
import { openExternalUrl, useFocusWhen } from '../../api/host'
import { useState } from '../../api/runtime'
import { Spine } from '../../components/Spine'
import type { DependencyNodeV2, DependencyPlanV2, UnitDetailV2, WorkstreamDetailResponse } from '../../types/api.generated'
import { domId } from '../rail/UnitSpine'
import { noUnitsCopy } from '../rail/WorkstreamMenu'
import type { Go } from './route'
import type { Named, ReasonLinks } from './UnitRow'
import { byUnitKey } from '../../components/StackReason'
import { ReasonLine, UnitList, UnitRow, stateWords } from './UnitRow'

export const INVESTIGATE = 'investigate'

/** A unit's served Change as a link to its forge page (plain `#n` without a URL); nothing without a Change. */
export function ChangeLink({ ctx, unit }: { ctx: PluginContext; unit: Pick<UnitDetailV2, 'change'> }) {
  const change = unit.change
  if (change === null) return null
  const label = `#${String(change.change_id)}`
  return change.url
    ? <button type="button" className="fc2-link" data-action="open-change" onClick={() => openExternalUrl(ctx, change.url ?? '')}>{label}</button>
    : <code className="fc2-mono">{label}</code>
}

/** A reason's links in the Inspector: a stack parent's Change opens on its forge, its Unit here. */
const reasonLinks = (ctx: PluginContext, go: Go): ReasonLinks => ({ onChange: url => openExternalUrl(ctx, url), onGo: key => go({ unit: key, stage: null }) })

/** The last chip press: the plan number to focus and a press count, so pressing the same chip again refocuses. */
interface Focus { readonly n: number; readonly seq: number }

interface RowProps { ctx: PluginContext; ws: string; node: DependencyNodeV2; unit: UnitDetailV2 | undefined; units: Named
  labels: readonly string[]; go: Go; focus: Focus | null; onFocus: (n: number) => void }

function DependsOn({ node, onFocus }: { node: DependencyNodeV2; onFocus: (n: number) => void }) {
  if (node.depends_on.length === 0) return <span className="fc2-dep-none">{'None'}</span>
  return <span className="fc2-dep-chips">
    {node.depends_on.map(n => <button key={String(n)} type="button" className="fc2-dep-chip" data-action="focus-dep" data-dep={n}
      aria-label={`Go to Unit ${String(n)}`} onClick={() => onFocus(n)}>{String(n)}</button>)}
  </span>
}

/** A matched node: its title opening the Inspector, then its served reason line. */
function UnitTitle({ ctx, node, unit, units, go }: { ctx: PluginContext; node: DependencyNodeV2; unit: UnitDetailV2; units: Named; go: Go }) {
  const reason = unit.queue_reason ?? null
  return <>
    <button key="t" type="button" className="fc2-link fc2-dep-open" data-action="open-unit" onClick={() => go({ unit: unit.key, stage: null })}>{node.title}</button>
    {reason === null ? null : <ReasonLine key="r" reason={reason} units={units} links={reasonLinks(ctx, go)} />}
  </>
}

/** One plan node; a node without a served unit (no Card yet) has a plain title, no Change and the state `Planned`. */
function PlanRow({ ctx, ws, node, unit, units, labels, go, focus, onFocus }: RowProps) {
  const ref = useFocusWhen<HTMLTableRowElement>(focus !== null && focus.n === node.number ? focus.seq : 0)
  return <tr ref={ref} id={`fc2-dep-${ws}-${String(node.number)}`} className="fc2-dep-row" tabIndex={-1} data-dep={node.number}
    data-unit={unit?.key} data-planned={unit === undefined ? 'true' : undefined}>
    <td key="n" className="fc2-dep-num">
      <span className="fc2-dep-lead">{String(node.number)}{unit === undefined ? null : <Spine key="s" states={unit.spine} labels={labels} />}</span>
    </td>
    <td key="t" className="fc2-dep-title">
      {unit === undefined ? <span className="fc2-dep-plain">{node.title}</span> : <UnitTitle ctx={ctx} node={node} unit={unit} units={units} go={go} />}
    </td>
    <td key="c" className="fc2-dep-change">{unit === undefined ? null : <ChangeLink ctx={ctx} unit={unit} />}</td>
    <td key="s" className="fc2-dep-state">{unit === undefined ? (node.unit_key === null ? 'Planned' : '') : stateWords(unit.state)}</td>
    <td key="d" className="fc2-dep-on"><DependsOn node={node} onFocus={onFocus} /></td>
  </tr>
}

const COLUMNS = ['Unit', 'Title', 'Change', 'State', 'Depends on']

/** The plan table in served node order, then the served units outside the plan as ordinary rows. */
function PlanTable({ ctx, detail, byKey, plan, go, labels }: { ctx: PluginContext; detail: WorkstreamDetailResponse; byKey: ReadonlyMap<string, UnitDetailV2>
  plan: DependencyPlanV2; go: Go; labels: readonly string[] }) {
  const [focus, setFocus] = useState<Focus | null>(null)
  const outside = plan.outside_unit_keys.flatMap(k => { const u = byKey.get(k); return u === undefined ? [] : [u] })
  const onFocus = (n: number) => setFocus(f => ({ n, seq: (f?.seq ?? 0) + 1 }))
  return <>
    <table key="t" className="fc2-deps" aria-labelledby="fc2-units-h">
      <thead key="h"><tr>{COLUMNS.map(c => <th key={c} scope="col">{c}</th>)}</tr></thead>
      <tbody key="b">
        {plan.nodes.map(node => <PlanRow key={String(node.number)} ctx={ctx} ws={detail.workstream} node={node} units={byKey} labels={labels} go={go}
          unit={node.unit_key === null ? undefined : byKey.get(node.unit_key)} focus={focus} onFocus={onFocus} />)}
      </tbody>
    </table>
    {outside.length === 0 ? null : <h4 key="oh" id="fc2-units-out" className="fc2-dep-outside">{'Outside the plan'}</h4>}
    {outside.length === 0 ? null : <ul key="o" className="fc2-units" aria-labelledby="fc2-units-out">
      {outside.map(u => <UnitRow key={u.key} unit={u} labels={labels} units={byKey} onOpen={() => go({ unit: u.key, stage: null })} links={reasonLinks(ctx, go)} />)}
    </ul>}
  </>
}

/** The workstream's Units: the plan table when a plan with nodes is served (even before the first unit), else the list. */
export function UnitsSection({ ctx, detail, go, labels }: { ctx: PluginContext; detail: WorkstreamDetailResponse; go: Go; labels: readonly string[] }) {
  const plan = detail.dependency_plan ?? null
  const planned = plan !== null && plan.nodes.length > 0 ? plan : null
  const byKey = byUnitKey(detail.units)
  if (detail.units.length === 0 && planned === null) return detail.mode === INVESTIGATE ? null : <p className="fc2-help">{noUnitsCopy(detail.framing)}</p>
  return <section className="fc2-sec" aria-labelledby="fc2-units-h" data-section="units">
    <h3 key="h" id="fc2-units-h" className="fc2-sec-head">{'Units'}</h3>
    {planned !== null
      ? <PlanTable key="p" ctx={ctx} detail={detail} byKey={byKey} plan={planned} go={go} labels={labels} />
      : <UnitList key="l" units={detail.units} byKey={byKey} labels={labels} doneId={domId('ovdone', detail.workstream)} current={() => false} onOpen={key => go({ unit: key, stage: null })} onChange={url => openExternalUrl(ctx, url)} />}
  </section>
}
