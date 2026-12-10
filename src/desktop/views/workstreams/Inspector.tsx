// The routed Unit Inspector (`?tab=workstreams&ws=<ws>[&unit=<key>][&stage=<stage>]`, `GET /v2/workstreams/{ws}`):
// breadcrumb, header, merged recap line, stage stepper and panel, rounds history, unit decisions and a sticky owner bar.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent } from 'react'
import { openExternalUrl } from '../../api/host'
import { useStatusQuery } from '../../api/live'
import { useEffect } from '../../api/runtime'
import { parseV2Error, refreshWorkstream } from '../../api/v2'
import { Badge } from '../../components/Badge'
import { CapabilityGate } from '../../components/Capability'
import { ScreenState } from '../../components/ScreenState'
import { Spine } from '../../components/Spine'
import { fmtAgo, plural, shortSha } from '../../pure/formatters'
import type { ActionV2, InboxItemV2, LedgerItem, UnitDetailV2, WorkstreamDetailResponse } from '../../types/api.generated'
import { useGlobalInbox } from '../inbox/data'
import { AuditLink } from '../rail/NavLink'
import { WorkstreamMenu, noUnitsCopy } from '../rail/WorkstreamMenu'
import { useTaxonomy, useWorkstreamDecisions, useWorkstreamDetail } from './data'
import type { Go, WsRoute } from './route'
import { RoundsHistory } from './Rounds'
import { Actions, StagePanel, framingGlyph, framingWord, stageSub } from './StagePanels'
import { UnitRow, unitStageLabels } from './UnitRow'

const FRAMING = 'framing'

interface Step { readonly stage: string; readonly label: string; readonly state: UnitDetailV2['spine'][number]; readonly sub: string }

/** Define/Design, then the unit's served `stage_flow` (oldest → newest). */
function stepsOf(detail: WorkstreamDetailResponse, unit: UnitDetailV2 | null): Step[] {
  const { define, design } = detail.framing
  const framing: Step = { stage: FRAMING, label: 'Define / Design', state: framingGlyph(design ?? define), sub: `Define ${framingWord(define)} · Design ${framingWord(design)}` }
  return [framing, ...(unit?.stage_flow ?? []).map(s => ({ stage: s.stage, label: s.label, state: s.status, sub: stageSub(s) }))]
}

/** The routed stage when it exists here; else the served `featured_stage`; else the furthest stage reached (framing without a unit). */
function selectedStage(steps: readonly Step[], routed: string | null, featured: string | undefined): string {
  for (const want of [routed, featured]) if (want != null && steps.some(s => s.stage === want)) return want
  const reached = steps.slice(1).filter(s => s.state !== 'pending' && s.state !== 'skipped')
  return (reached.at(-1) ?? steps[1] ?? steps[0])?.stage ?? FRAMING
}

const ARROWS: Readonly<Record<string, number>> = { ArrowLeft: -1, ArrowRight: 1 }

function Stepper({ steps, stage, go }: { steps: readonly Step[]; stage: string; go: Go }) {
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const step = Object.hasOwn(ARROWS, e.key) ? ARROWS[e.key] ?? 0 : 0
    const next = steps[(steps.findIndex(s => s.stage === stage) + step + steps.length) % steps.length]
    if (step === 0 || next === undefined) return
    e.preventDefault()
    go({ stage: next.stage })
    try { globalThis.document?.getElementById?.(`fc2-step-${next.stage}`)?.focus?.() } catch { /* focus is best-effort */ }
  }
  return <div className="fc2-stepper" role="tablist" aria-label="Stages, oldest to newest" onKeyDown={onKeyDown}>
    {steps.map(s => <button key={s.stage} type="button" role="tab" id={`fc2-step-${s.stage}`} className="fc2-step" data-stage={s.stage} aria-selected={s.stage === stage ? 'true' : 'false'}
      aria-controls="fc2-stage-panel" tabIndex={s.stage === stage ? 0 : -1} onClick={() => go({ stage: s.stage })}>
      <Spine key="g" states={[s.state]} labels={[s.label]} />
      <span key="n" className="fc2-step-name">{s.label}</span>
      <span key="s" className="fc2-step-sub">{s.sub}</span>
    </button>)}
  </div>
}

function ChangeLink({ ctx, unit }: { ctx: PluginContext; unit: UnitDetailV2 }) {
  const change = unit.change
  if (change === null) return null
  const label = `#${String(change.change_id)}`
  return change.url
    ? <button type="button" className="fc2-link" data-action="open-change" onClick={() => openExternalUrl(ctx, change.url ?? '')}>{label}</button>
    : <code className="fc2-mono">{label}</code>
}

/** The merged unit's one-line recap above its stepper: badge, change, merge method and head. */
function Recap({ ctx, unit }: { ctx: PluginContext; unit: UnitDetailV2 }) {
  const sha = unit.merge_gate?.head_sha ?? unit.change?.head_sha ?? null
  return <section className="fc2-recap" aria-label="Merge recap">
    <Badge key="b" tone="ok" size="md">{unit.badge}</Badge>
    <span key="t" className="fc2-recap-text">
      <ChangeLink key="c" ctx={ctx} unit={unit} />
      {unit.merge_gate?.method ? <span key="m">{` · ${unit.merge_gate.method}`}</span> : null}
      {sha ? <code key="s" className="fc2-mono">{` ${shortSha(sha)}`}</code> : null}
    </span>
  </section>
}

const NO_DECISIONS = 'No one has had to decide anything on this unit.'

/** This unit's rows of the loaded Ledger pages (deduped by id), oldest first. */
function unitRows(unit: UnitDetailV2, scanned: readonly LedgerItem[]): LedgerItem[] {
  const ids = new Set(unit.rounds.flatMap(r => r.cards.map(c => c.id)))
  const byId = new Map(scanned.filter(d => d.card_id !== null && ids.has(d.card_id)).map(d => [d.id, d]))
  return [...byId.values()].sort((a, b) => (a.ts_ms ?? 0) - (b.ts_ms ?? 0))
}

function DecisionList({ rows }: { rows: readonly LedgerItem[] }) {
  return <ul className="fc2-decisions">{rows.map(d => <li key={d.id} className="fc2-decision" data-id={d.id}>
    <span key="w" className="fc2-help">{fmtAgo(d.ts)}</span>
    <span key="l" className="fc2-decision-label">{d.label}</span>
    <Badge key="r" tone={d.result_tone}>{d.result_label}</Badge>
    <span key="a" className="fc2-help">{d.actor}</span>
    {d.why ? <span key="y" className="fc2-decision-why">{d.why}</span> : null}
  </li>)}</ul>
}

/**
 * The unit's decisions from the workstream's human Ledger rows, keyset-paged: while older rows remain it never claims
 * there are none, it says how many rows were searched and offers "Load older decisions".
 */
function DecisionsBody({ ctx, ws, unit }: { ctx: PluginContext; ws: string; unit: UnitDetailV2 }) {
  const { query, paused, older } = useWorkstreamDecisions(ctx, ws)
  const scanned = older.pages.flatMap(p => p.items)
  const rows = unitRows(unit, scanned)
  return <ScreenState query={query} paused={paused} isEmpty={() => rows.length === 0 && !older.canLoad} empty={NO_DECISIONS}>
    {() => <>
      {rows.length === 0
        ? <p key="l" className="fc2-help" data-empty="window">{`No decisions in the newest ${plural(scanned.length, 'workstream row', 'workstream rows')}.`}</p>
        : <DecisionList key="l" rows={rows} />}
      {older.canLoad
        ? <button key="more" type="button" className="fc2-btn fc2-more" data-action="load-older-decisions" disabled={older.busy} aria-busy={older.busy ? 'true' : 'false'} onClick={() => { void older.load() }}>{'Load older decisions'}</button>
        : null}
      {older.error ? <p key="err" className="fc2-err" role="alert">{older.error}</p> : null}
    </>}
  </ScreenState>
}

function UnitDecisions({ ctx, ws, unit }: { ctx: PluginContext; ws: string; unit: UnitDetailV2 }) {
  const { status } = useStatusQuery(ctx)
  return <section className="fc2-sec" aria-labelledby="fc2-dec-h" data-section="decisions">
    <div key="h" className="fc2-sec-head">
      <h3 key="t" id="fc2-dec-h">{'Decisions on this unit'}</h3>
      <span key="m" className="fc2-sec-note">{'by people, oldest to newest'}</span>
    </div>
    <CapabilityGate key="g" status={status} requires={['v2_trail']} surface="Unit decisions">
      {() => <DecisionsBody ctx={ctx} ws={ws} unit={unit} />}
    </CapabilityGate>
  </section>
}

const UNSETTLED: ReadonlySet<string | null> = new Set(['bad', 'warn'])

/**
 * Sticky owner bar: the served actions, else the matching inbox item's sentence and context, else "Nothing needed
 * from you" unless the served tone is `bad`/`warn` (a rejected unit without an action is not settled); else no bar.
 */
function ActionBar({ ctx, actions, item, tone }: { ctx: PluginContext; actions: readonly ActionV2[]; item: InboxItemV2 | undefined; tone: string | null }) {
  const text = item ? [item.sentence, item.context].filter(Boolean).join(' ') : actions.length === 0 && !UNSETTLED.has(tone) ? 'Nothing needed from you' : ''
  if (!text && actions.length === 0) return null
  return <div className="fc2-actbar" role="region" aria-label="Owner action">
    {text ? <p key="t" className="fc2-actbar-text">{text}</p> : null}
    {actions.length > 0 ? <Actions key="a" ctx={ctx} actions={actions} /> : null}
  </div>
}

function NotHere({ title, go }: { title: string; go: Go }) {
  return <div className="fc2-calm" data-empty="not-found" role="status">
    <h3 key="h" className="fc2-calm-title">{title}</h3>
    <button key="b" type="button" className="fc2-link" data-action="back-to-workstreams" onClick={() => go({ ws: null, unit: null, stage: null })}>{'Back to Workstreams'}</button>
  </div>
}

function Breadcrumb({ detail, unit, go }: { detail: WorkstreamDetailResponse; unit: UnitDetailV2 | null; go: Go }) {
  return <nav className="fc2-bc" aria-label="Breadcrumb">
    <button key="w" type="button" className="fc2-link" data-action="crumb-workstreams" onClick={() => go({ ws: null, unit: null, stage: null })}>{'Workstreams'}</button>
    <span key="s1" aria-hidden="true">{'/'}</span>
    {unit === null
      ? <span key="t" aria-current="page">{detail.title}</span>
      : [<button key="t" type="button" className="fc2-link" data-action="crumb-ws" onClick={() => go({ unit: null, stage: null })}>{detail.title}</button>,
        <span key="s2" aria-hidden="true">{'/'}</span>, <span key="u" aria-current="page">{unit.title}</span>]}
  </nav>
}

/** Unit header: badge, change, repo. Workstream header: badge, repo, audit link and the workstream menu (Archive). */
function Header({ ctx, detail, unit }: { ctx: PluginContext; detail: WorkstreamDetailResponse; unit: UnitDetailV2 | null }) {
  return <header className="fc2-view-head fc2-insp-head">
    <h2 key="t" className="fc2-view-title">{unit?.title ?? detail.title}</h2>
    <div key="m" className="fc2-insp-meta">
      {unit === null ? <Badge key="b" tone={detail.tone}>{detail.status_label}</Badge> : <Badge key="b" tone={unit.tone ?? 'muted'}>{unit.badge}</Badge>}
      {unit === null ? null : <ChangeLink key="c" ctx={ctx} unit={unit} />}
      <span key="r" className="fc2-help">{detail.repo ?? 'No repository'}</span>
      {unit === null ? <AuditLink key="a" count={detail.audit_count} workstream={detail.workstream} /> : null}
      {unit === null ? <WorkstreamMenu key={`menu:${detail.workstream}`} ctx={ctx} ws={detail} inWorkstreams /> : null}
    </div>
  </header>
}

interface ContentProps { ctx: PluginContext; detail: WorkstreamDetailResponse; route: WsRoute; go: Go }

function UnitsSection({ detail, go, labels }: { detail: WorkstreamDetailResponse; go: Go; labels: readonly string[] }) {
  if (detail.units.length === 0) return <p className="fc2-help">{noUnitsCopy(detail.framing)}</p>
  return <section className="fc2-sec" aria-labelledby="fc2-units-h" data-section="units">
    <h3 key="h" id="fc2-units-h" className="fc2-sec-head">{'Units'}</h3>
    <ul key="l" className="fc2-units">{detail.units.map(u => <UnitRow key={u.key} unit={u} labels={labels} onOpen={() => go({ unit: u.key, stage: null })} />)}</ul>
  </section>
}

/** The stepper and the selected stage panel for every unit state; a merged unit adds its recap line above. */
function Stages({ ctx, detail, unit, route, go }: Omit<ContentProps, 'route'> & { route: WsRoute; unit: UnitDetailV2 | null }) {
  const steps = stepsOf(detail, unit)
  const stage = selectedStage(steps, route.stage, unit?.featured_stage)
  return <>
    {unit !== null && unit.state === 'merged' ? <Recap key="recap" ctx={ctx} unit={unit} /> : null}
    <Stepper key="steps" steps={steps} stage={stage} go={go} />
    <StagePanel key="panel" ctx={ctx} detail={detail} unit={unit} stage={stage} title={steps.find(s => s.stage === stage)?.label ?? ''} />
  </>
}

function UnitSections({ ctx, detail, unit }: { ctx: PluginContext; detail: WorkstreamDetailResponse; unit: UnitDetailV2 }) {
  return <>
    <RoundsHistory key="hist" rounds={unit.rounds} />
    <UnitDecisions key="dec" ctx={ctx} ws={detail.workstream} unit={unit} />
  </>
}

function InspectorContent({ ctx, detail, route, go }: ContentProps) {
  const unit = route.unit === null ? null : detail.units.find(u => u.key === route.unit) ?? null
  const taxonomy = useTaxonomy(ctx)
  const inbox = useGlobalInbox(ctx).inbox.data
  if (route.unit !== null && unit === null) return <NotHere title="That unit is not in this workstream" go={go} />
  const item = inbox?.items.find(i => i.workstream === detail.workstream && i.unit_key === (unit?.key ?? null))
  return <>
    <Breadcrumb key="bc" detail={detail} unit={unit} go={go} />
    <Header key="h" ctx={ctx} detail={detail} unit={unit} />
    <Stages key="stages" ctx={ctx} detail={detail} unit={unit} route={route} go={go} />
    {unit === null
      ? <UnitsSection key="units" detail={detail} go={go} labels={unitStageLabels(taxonomy)} />
      : <UnitSections key="unit" ctx={ctx} detail={detail} unit={unit} />}
    <ActionBar key="bar" ctx={ctx} actions={unit?.actions ?? detail.actions} item={item} tone={unit === null ? detail.tone : unit.tone} />
  </>
}

function InspectorBody({ ctx, ws, route, go }: { ctx: PluginContext; ws: string; route: WsRoute; go: Go }) {
  const { status } = useStatusQuery(ctx)
  const { query, paused } = useWorkstreamDetail(ctx, ws)
  const statusData = status.data
  // Opening the Inspector kicks the server's Merge Gate / summary refresh (throttled to once per 60 s per workstream).
  useEffect(() => { refreshWorkstream(ctx, statusData, ws) }, [ctx, statusData, ws])
  if (query.data === undefined && query.isError && parseV2Error(query.error).status === 404) return <NotHere title="That workstream is not here" go={go} />
  return <ScreenState query={query} paused={paused}>
    {detail => <InspectorContent key={`${detail.workstream}\u0000${route.unit ?? ''}`} ctx={ctx} detail={detail} route={route} go={go} />}
  </ScreenState>
}

/** The Unit Inspector for `ws`; needs `v2_workstreams` (and posts `POST /v2/refresh` only when `v2_refresh` is served). */
export function Inspector({ ctx, ws, route, go }: { ctx: PluginContext; ws: string; route: WsRoute; go: Go }) {
  const { status } = useStatusQuery(ctx)
  return <div className="fc2-inspector" data-ws={ws}>
    <CapabilityGate key="g" status={status} requires={['v2_workstreams']} surface="The Unit Inspector">
      {() => <InspectorBody ctx={ctx} ws={ws} route={route} go={go} />}
    </CapabilityGate>
  </div>
}

