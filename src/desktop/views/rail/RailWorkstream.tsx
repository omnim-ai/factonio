import type { PluginContext } from '@hermes/plugin-sdk'
import type { Disclosure, Go } from '../../api/host'
import { useState } from '../../api/runtime'
import { Badge, TONE_GLYPH, pausedGlyph } from '../../components/Badge'
import { useServedGates } from '../../components/CiEvidence'
import { DoneSection } from '../../components/DoneSection'
import { slot } from '../../pure/cards'
import type { TaxonomyResponse, UnitSummaryV2, WorkstreamDetailResponse, WorkstreamSummaryV2 } from '../../types/api.generated'
import type { ScreenQuery } from '../../components/ScreenState'
import { DependenciesRow, PlannedGroup, ReasonLines, UnitDependencies, planOf, plannedNodes, reasonOf, shownPlan } from './Dependencies'
import type { GoTo } from './Dependencies'
import { WorkstreamDecisions } from './Decisions'
import { FramingRows, framingRunning } from './FramingRows'
import type { FramingPhase } from './FramingRows'
import { PendingCue, PendingRows, SharedHarness } from './PendingRows'
import { ACTIVE_STATUSES, doneId, unitId, useWorkstreamDetail } from './railData'
import { UnitRow } from './UnitRow'
import type { WhyLink } from './UnitRow'
import { domId } from './UnitSpine'
import { inDone, waitingIn } from './usePending'
import type { Asks } from './usePending'
import { WorkstreamMenu, noUnitsCopy } from './WorkstreamMenu'

const CHEVRON = <svg className="fc2-chev" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="m6 3.5 4.5 4.5L6 12.5" /></svg>

/** A `Show unit` request: its workstream stays listed; that unit's row scrolls into view and takes focus, once. */
export interface ShownUnit extends Go { readonly workstream: string; readonly id: string }

interface SectionProps {
  ctx: PluginContext
  ws: WorkstreamSummaryV2
  asks: Asks
  taxonomy: TaxonomyResponse | null
  /** The rail's open/closed choices (workstreams, Done groups, units, stages). */
  open: Disclosure
  shown: ShownUnit | null
}

/** The DOM ids of the section's unit lists: the units not done, and those inside `Done · N`. */
interface ListIds { rest: string; done: string }

/** Whether `u`'s spine is open: closed until the owner opens it. */
const unitOpen = (open: Disclosure, workstream: string, u: UnitSummaryV2) => open.isOpen(unitId(workstream, u.key), false)

/** Which of its units sit under `Done · N`. */
const doneIn = (p: Pick<SectionProps, 'asks' | 'ws'>) => inDone(p.asks.pending.held, p.ws.workstream)

/** Whether the `Done · N` group is open: closed until chosen, or while a reveal's question is under one of its units. */
const doneOpen = (p: SectionProps): boolean => {
  const within = p.asks.pending.uncovered
  return p.open.isOpen(doneId(p.ws.workstream), false) || (within?.ws === p.ws.workstream && p.ws.units.some(u => u.key === within.unit && doneIn(p)(u)))
}

/** Served running work: a running card, unit or Define / Design step. */
const isRunning = (ws: WorkstreamSummaryV2) => ws.running_count > 0 || ws.units.some(u => u.state === 'running') || framingRunning(ws)

/** The row under the title, open or collapsed: the served status (its tone glyph in the gutter under the chevron) and
 * served reason, `· Quick` for a served Quick workstream, then `Units x/y` done at its end (omitted with no units). A
 * collapsed workstream with running work and no tone glyph shows one running mark there (a served paused one the
 * two-bar glyph instead); open, its running phase
 * or unit carries it. Collapsed over pending questions, it says how many (`waiting`). */
const statusGlyph = (ws: WorkstreamSummaryV2, open: boolean) => pausedGlyph(ws.paused) ?? TONE_GLYPH[ws.tone] ?? (!open && isRunning(ws) ? 'running' : null)

function Meta({ ws, open, waiting }: { ws: WorkstreamSummaryV2; open: boolean; waiting: number }) {
  const total = ws.planned_units ?? ws.units.length
  const reason = typeof ws.status_reason === 'string' && ws.status_reason.trim() !== '' ? ws.status_reason : null
  const glyph = statusGlyph(ws, open)
  return <div className="fc2-rws-meta">
    <Badge key="s" tone={ws.tone} glyph={glyph}>{reason === null ? ws.status_label : `${ws.status_label} \u00b7 ${reason}`}</Badge>
    {ws.mode === 'quick' ? <span key="q" className="fc2-rws-mode">{'\u00b7 Quick'}</span> : null}
    {open ? null : <PendingCue key="p" count={waiting} />}
    {total === 0 ? null : <span key="n" className="fc2-rws-count" aria-label={`${ws.done_units} of ${total} units done`}>{'Units '}<b>{`${ws.done_units}/${total}`}</b></span>}
  </div>
}

/** A local focus or highlight request on one card, honoured once (each request is its own object). */
interface Pointed extends Go { readonly key: string }

/** The section's dependency view: the shown plan (null: no `Dependencies` row), whether it is open, and the requests. */
interface DepsState {
  plan: ReturnType<typeof shownPlan>; open: boolean; jump: Pointed | null; lit: Pointed | null
  onGo: GoTo; onWhy: (key: string) => void; toggle: () => void
}

type UnitsProps = SectionProps & { units: readonly UnitSummaryV2[]; detail: ScreenQuery<WorkstreamDetailResponse>; paused: boolean; deps: DepsState; listId: string }

/** A Queued badge with a served reason: opens `Dependencies` at its card when the row exists, else its reason inline. */
function whyOf(ctx: PluginContext, u: UnitSummaryV2, ws: WorkstreamSummaryV2, deps: DepsState): WhyLink | null {
  const reason = reasonOf(u)
  if (reason === null) return null
  return { reason: <ReasonLines ctx={ctx} reason={reason} units={ws.units} onGo={deps.onGo} />, open: deps.plan === null ? null : () => deps.onWhy(u.key) }
}

function Units({ ctx, ws, units, asks, taxonomy, open, detail, paused, shown, deps, listId }: UnitsProps) {
  const plan = deps.open ? deps.plan : null
  return <ul className="fc2-rws-units" id={listId}>
    {units.map(u => {
      const id = unitId(ws.workstream, u.key)
      return <UnitRow key={u.key} ctx={ctx} workstream={ws.workstream} unit={u} id={id} detail={detail} paused={paused} asks={asks}
        taxonomy={taxonomy} open={open.isOpen(id, false)} onOpen={next => open.set(id, next)} disclosure={open} focus={shown?.id === id ? shown : null}
        jump={deps.jump?.key === u.key ? deps.jump : null} lit={deps.open && deps.lit?.key === u.key ? deps.lit : null} why={whyOf(ctx, u, ws, deps)}
        deps={plan === null ? null : <UnitDependencies key="deps" ctx={ctx} plan={plan} unit={u} units={ws.units} onGo={deps.onGo} />} />
    })}
  </ul>
}

/** The served units not done, then the trailing `Done · N`, which says how many questions it hides while closed. */
function UnitGroups(p: Omit<UnitsProps, 'units' | 'listId'> & { listIds: ListIds }) {
  const isIn = doneIn(p)
  const done = p.ws.units.filter(isIn)
  const rest = p.ws.units.filter(u => !isIn(u))
  const open = doneOpen(p)
  return [
    rest.length > 0 ? <Units key="u" {...p} units={rest} listId={p.listIds.rest} /> : null,
    done.length === 0 ? null : <DoneSection key="d" id={domId('done', p.ws.workstream)} count={done.length} open={open} onToggle={() => p.open.set(doneId(p.ws.workstream), !open)}
      cue={open ? null : <PendingCue count={waitingIn(p.asks, p.ws.workstream, done.map(u => u.key))} />}>
      <Units {...p} units={done} listId={p.listIds.done} />
    </DoneSection>,
  ]
}

/** The section's `Dependencies` disclosure (closed at first) and its local focus and highlight requests; a link to a
 * card first calls `reveal` (a done card's collapsed `Done · N` opens). */
function useDeps(ws: WorkstreamSummaryV2, reveal: GoTo): DepsState {
  const [open, setOpen] = useState(false)
  const [jump, setJump] = useState<Pointed | null>(null)
  const [lit, setLit] = useState<Pointed | null>(null)
  const plan = shownPlan(planOf(ws))
  return {
    plan, open: open && plan !== null, jump, lit,
    onGo: key => { reveal(key); setJump({ key }) },
    onWhy: key => { setOpen(true); setLit({ key }) },
    toggle: () => { setOpen(!open); setLit(null) },
  }
}

/** A collapsed `Done · N` opens when `key` is one of its cards (a dependency link to it). */
function openDoneAt(p: SectionProps, key: string) {
  if (p.ws.units.some(u => u.key === key && doneIn(p)(u))) p.open.set(doneId(p.ws.workstream), true)
}

/** What an open `Dependencies` row controls: each shown unit list, then the planned group (`plannedId`, '' without). */
const depsControls = (visible: readonly UnitSummaryV2[], done: (u: UnitSummaryV2) => boolean, ids: ListIds, plannedId: string) =>
  [visible.some(u => !done(u)) ? ids.rest : '', visible.some(done) ? ids.done : '', plannedId].filter(Boolean).join(' ')

/** The ids of every need this workstream, its framing and its units are served with. */
const namedNeeds = (ws: WorkstreamSummaryV2): readonly string[] =>
  [...(ws.needs ?? []), ws.framing_need, ...ws.units.map(u => u.need)].flatMap(n => (n ? [n.item_id] : []))

/**
 * An open section, from the list summary: Define and Design, the questions of the workstream itself, the unit rows or the empty copy, then its Decisions. The
 * one workstream detail query (shared by its rows) is enabled only while one of its visible units (a collapsed Done
 * hides its own) or framing rows is open: closed or hidden rows never read it.
 */
function Body(p: SectionProps) {
  const [framing, setFraming] = useState<FramingPhase | null>(null)
  const doneShown = doneOpen(p)
  const visible = doneShown ? p.ws.units : p.ws.units.filter(u => !doneIn(p)(u))
  const anyOpen = framing !== null || visible.some(u => unitOpen(p.open, p.ws.workstream, u))
  const { query, paused } = useWorkstreamDetail(p.ctx, p.ws.workstream, anyOpen)
  useServedGates(p.ctx, p.ws.workstream, query.data?.units)
  const deps = useDeps(p.ws, key => { if (!doneShown) openDoneAt(p, key) })
  const listIds = { rest: domId('wu', p.ws.workstream), done: domId('wud', p.ws.workstream) }
  const plannedId = domId('wp', p.ws.workstream)
  return <div className="fc2-rws-body">
    <FramingRows key="r" ctx={p.ctx} ws={p.ws} asks={p.asks} taxonomy={p.taxonomy} detail={query.data} open={framing} onOpen={setFraming} />
    <PendingRows key="asks" asks={p.asks} at={slot('workstream', p.ws.workstream)} label={p.ws.title} />
    <SharedHarness key="sh" asks={p.asks} named={namedNeeds(p.ws)} />
    {deps.plan === null ? null : <DependenciesRow key="dr" plan={deps.plan} open={deps.open} onToggle={deps.toggle}
      controls={depsControls(visible, doneIn(p), listIds, plannedNodes(deps.plan).length > 0 ? plannedId : '')} />}
    {p.ws.units.length > 0 ? <UnitGroups key="u" {...p} detail={query} paused={paused} deps={deps} listIds={listIds} />
      : framingRunning(p.ws) ? null : <p key="e" className="fc2-rws-sum">{noUnitsCopy(p.ws.framing)}</p>}
    {deps.open && deps.plan !== null ? <PlannedGroup key="pg" plan={deps.plan} units={p.ws.units} onGo={deps.onGo} id={plannedId} /> : null}
    <WorkstreamDecisions key="d" ctx={p.ctx} workstream={p.ws.workstream} count={p.ws.human_decision_count} id={domId('wd', p.ws.workstream)} />
  </div>
}

/** A workstream card: its head plate (the collapsible title; it starts open unless served `done`, and from then on only
 * the owner, a `Show unit` or a visit to one of its questions opens or closes it; the menu; the status row) over its
 * paper body (framing, questions, unit cards, the Decisions foot). */
export function RailWorkstream(p: SectionProps) {
  const [startsOpen] = useState(() => ACTIVE_STATUSES.has(p.ws.status))
  const open = p.open.isOpen(p.ws.workstream, startsOpen) || p.asks.pending.uncovered?.ws === p.ws.workstream
  const setOpen = (next: boolean) => p.open.set(p.ws.workstream, next)
  return <section className="fc2-rws" data-ws={p.ws.workstream} data-status={p.ws.status}>
    <div key="c" className="fc2-rws-cap">
      <div key="h" className="fc2-rws-head">
        <h3 key="t" className="fc2-rws-title">
          <button type="button" className="fc2-rws-toggle" data-action="toggle-ws" aria-expanded={open ? 'true' : 'false'} onClick={() => setOpen(!open)}>
            {CHEVRON}
            <span key="t" className="fc2-rws-name">{p.ws.title}</span>
          </button>
        </h3>
        <WorkstreamMenu key="m" ctx={p.ctx} ws={p.ws} />
      </div>
      <Meta key="s" ws={p.ws} open={open} waiting={waitingIn(p.asks, p.ws.workstream)} />
    </div>
    {open ? <Body key="b" {...p} /> : null}
  </section>
}
