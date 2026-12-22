// A rail workstream's Unit dependencies, from its served `dependency_plan` and each Queued Unit's served `queue_reason`
// only (never from titles, Changes, order or spec text): the quiet `Dependencies` row under Define and Design, each
// card's lines under its line 2, the `Planned · No card yet` group and the reason lines `Why?` shows. Every Unit named
// is its exact served title, a link that focuses its card in this workstream; a node with no card is plain text.
import type { DependencyNodeV2, DependencyPlanV2, QueueReasonV2, UnitSummaryV2, WorkstreamSummaryV2 } from '../../types/api.generated'
import { CHEVRON } from '../../components/Disclosure'
import { ReasonSentence, parentUnitKey } from '../../components/StackReason'

/** The served plan; null when absent (an older backend), null (no usable plan) or outside the contract. */
export function planOf(ws: WorkstreamSummaryV2): DependencyPlanV2 | null {
  const plan = (ws as { dependency_plan?: unknown }).dependency_plan
  if (typeof plan !== 'object' || plan === null) return null
  const p = plan as Partial<DependencyPlanV2>
  return Array.isArray(p.nodes) && Array.isArray(p.outside_unit_keys) ? plan as DependencyPlanV2 : null
}

/** A Unit's served reason with a sentence; null when absent (an older backend or not Queued) or outside the contract. */
export function reasonOf(u: UnitSummaryV2): QueueReasonV2 | null {
  const reason = (u as { queue_reason?: unknown }).queue_reason
  if (typeof reason !== 'object' || reason === null) return null
  const r = reason as Partial<QueueReasonV2>
  return typeof r.sentence === 'string' && r.sentence.trim() !== '' && Array.isArray(r.on) ? reason as QueueReasonV2 : null
}

/** The plan's nodes with no card yet, in plan order. */
export const plannedNodes = (plan: DependencyPlanV2): DependencyNodeV2[] => plan.nodes.filter(n => n.unit_key === null)

/** The plan the `Dependencies` row shows: one with an edge or a node with no card; else null (nothing to add). */
export const shownPlan = (plan: DependencyPlanV2 | null): DependencyPlanV2 | null =>
  plan !== null && plan.nodes.some(n => n.unit_key === null || (Array.isArray(n.depends_on) && n.depends_on.length > 0)) ? plan : null

/** Focus a served Unit's card (by key) in this workstream. */
export type GoTo = (unitKey: string) => void

/** `units`: the Workstream's one key index (`byUnitKey`), shared by every line. */
interface Named { units: ReadonlyMap<string, UnitSummaryV2>; onGo: GoTo }

/** A served Unit by key, as its exact served title linking to its card; a key with no served card is plain `title`. */
function UnitRef({ units, onGo, unitKey, title }: Named & { unitKey: string | null; title: string }) {
  const unit = unitKey === null ? undefined : units.get(unitKey)
  if (unit === undefined) return <span className="fc2-dep-ref">{title}</span>
  return <button type="button" className="fc2-link fc2-dep-ref" data-action="go-unit" data-unit={unit.key} onClick={() => onGo(unit.key)}>{unit.title}</button>
}

/** Hand a served Change URL to the host. */
export type OpenChange = (url: string) => void

/** A served reason: its sentence (a stack parent's reference opens its Change), then each Unit it names, a stack
 * parent's own Unit last (a key with no served card is left out: no title to show). */
export function ReasonLines({ reason, units, onGo, onChange }: Named & { reason: QueueReasonV2; onChange: OpenChange }) {
  const parent = parentUnitKey(reason)
  return [
    <p key="s" className="fc2-dep-why"><ReasonSentence reason={reason} onOpenChange={onChange} /></p>,
    ...[...reason.on, ...(parent === null ? [] : [parent])].filter(k => units.has(k))
      .map(k => <UnitRef key={`on/${k}`} units={units} onGo={onGo} unitKey={k} title={k} />),
  ]
}

/** A node's direct plan parents: `Depends on:` then one reference per line; a root says so. */
function Parents({ plan, node, units, onGo }: Named & { plan: DependencyPlanV2; node: DependencyNodeV2 }) {
  const parents = (Array.isArray(node.depends_on) ? node.depends_on : []).flatMap(n => plan.nodes.filter(p => p.number === n))
  if (parents.length === 0) return <p className="fc2-dep-note">{'No dependencies in the plan.'}</p>
  return [
    <p key="l" className="fc2-dep-note">{'Depends on:'}</p>,
    ...parents.map(p => <UnitRef key={`p/${p.number}`} units={units} onGo={onGo} unitKey={p.unit_key} title={p.title} />),
  ]
}

/** An open `Dependencies` row's lines on one card: its served reason, then its plan parents or that it is outside. */
export function UnitDependencies({ plan, unit, units, onGo, onChange }: Named & { plan: DependencyPlanV2; unit: UnitSummaryV2; onChange: OpenChange }) {
  const reason = reasonOf(unit)
  const node = plan.nodes.find(n => n.unit_key === unit.key)
  const outside = node === undefined && plan.outside_unit_keys.includes(unit.key)
  return <div className="fc2-dep" data-unit={unit.key}>
    {reason === null ? null : <ReasonLines key="r" reason={reason} units={units} onGo={onGo} onChange={onChange} />}
    {node === undefined ? null : <Parents key="p" plan={plan} node={node} units={units} onGo={onGo} />}
    {outside ? <p key="o" className="fc2-dep-note">{'This Unit is outside the plan.'}</p> : null}
  </div>
}

/** After the cards: the plan's nodes with no card, plain served titles and their direct dependencies; none, nothing. */
export function PlannedGroup({ plan, units, onGo, id }: Named & { plan: DependencyPlanV2; id: string }) {
  const nodes = plannedNodes(plan)
  if (nodes.length === 0) return null
  return <div className="fc2-dep-planned" id={id}>
    <p key="h" className="fc2-dep-kicker">{'Planned \u00b7 No card yet'}</p>
    <ul key="l" className="fc2-dep-nodes">
      {nodes.map(n => <li key={n.number} className="fc2-dep-node" data-number={n.number}>
        <strong key="t" className="fc2-dep-title">{n.title}</strong>
        <Parents key="p" plan={plan} node={n} units={units} onGo={onGo} />
      </li>)}
    </ul>
  </div>
}

/** The quiet, initially closed `Dependencies` row (`· N planned` with nodes that have no card yet). */
export function DependenciesRow({ plan, open, controls, onToggle }: { plan: DependencyPlanV2; open: boolean; controls: string; onToggle: () => void }) {
  const planned = plannedNodes(plan).length
  return <div className="fc2-rws-deps">
    <button type="button" className="fc2-disc-btn" data-action="toggle-deps" aria-expanded={open ? 'true' : 'false'} aria-controls={open ? controls : undefined} onClick={onToggle}>
      {CHEVRON}
      <span key="l">{'Dependencies'}</span>
      {planned === 0 ? null : <span key="n" className="fc2-rws-deps-n">{` \u00b7 ${planned} planned`}</span>}
    </button>
  </div>
}
