// The routed Unit Inspector (`?tab=work&ws=<ws>[&unit=<key>][&stage=<stage>]`, `GET /v2/workstreams/{ws}`): breadcrumb,
// header, merged recap line, stage stepper and panel, an investigation's report, rounds history, unit decisions and a
// sticky owner bar.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent } from 'react'
import { openExternalUrl } from '../../api/host'
import { useStatusQuery, useV2Query } from '../../api/live'
import { useEffect } from '../../api/runtime'
import { getReport, parseV2Error, refreshWorkstream, v2Key } from '../../api/v2'
import type { ReportResponse } from '../../api/v2'
import { Badge } from '../../components/Badge'
import { CapabilityGate } from '../../components/Capability'
import { ScreenState } from '../../components/ScreenState'
import { Spine } from '../../components/Spine'
import { shortSha } from '../../pure/formatters'
import type { ActionV2, InboxItemV2, UnitDetailV2, WorkstreamDetailResponse } from '../../types/api.generated'
import { useGlobalInbox } from '../inbox/data'
import { ReplyInChat } from '../inbox/InboxItem'
import { UnitDecisionPages } from '../rail/Decisions'
import { AuditLink } from '../rail/NavLink'
import { WorkstreamMenu, noUnitsCopy } from '../rail/WorkstreamMenu'
import { useTaxonomy, useWorkstreamDetail } from './data'
import type { Go, WsRoute } from './route'
import { RoundsHistory } from './Rounds'
import { Actions, STAGE_ACTION_KINDS, StagePanel, framingGlyph, framingWord, stageSub } from './StagePanels'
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

/** Rows per keyset page of the Inspector's unit decisions. */
export const UNIT_DECISIONS_PAGE = 20

/** This unit's decisions by people from the server unit filter (`/v2/trail?workstream=&unit=`), newest first. */
function UnitDecisions({ ctx, ws, unit }: { ctx: PluginContext; ws: string; unit: UnitDetailV2 }) {
  const { status } = useStatusQuery(ctx)
  return <section className="fc2-sec" aria-labelledby="fc2-dec-h" data-section="decisions">
    <div key="h" className="fc2-sec-head">
      <h3 key="t" id="fc2-dec-h">{'Decisions on this unit'}</h3>
      <span key="m" className="fc2-sec-note">{'by people, newest first'}</span>
    </div>
    <CapabilityGate key="g" status={status} requires={['v2_trail']} surface="Unit decisions">
      {() => <UnitDecisionPages ctx={ctx} workstream={ws} unitKey={unit.key} limit={UNIT_DECISIONS_PAGE} />}
    </CapabilityGate>
  </section>
}

const NO_REPORT = 'The investigation has not written its report yet. It appears here when the investigate card finishes.'

/** An investigation's report as plain text (`GET /workstreams/{ws}/report`): barrier-scrubbed, bounded, read-only. */
function Report({ ctx, ws }: { ctx: PluginContext; ws: string }) {
  const { query, paused } = useV2Query<ReportResponse>(ctx, { queryKey: v2Key('workstream', ws, 'report'), queryFn: () => getReport(ctx, ws) })
  const missing = (r: ReportResponse) => r.exists !== true || typeof r.content !== 'string'
  return <section className="fc2-sec" aria-labelledby="fc2-rep-h" data-section="report">
    <div key="h" className="fc2-sec-head">
      <h3 key="t" id="fc2-rep-h">{'Report'}</h3>
      <span key="m" className="fc2-sec-note">{'read-only investigation'}</span>
    </div>
    <ScreenState key="s" query={query} paused={paused} isEmpty={missing} empty={NO_REPORT}>
      {r => <>
        {r.truncated ? <p key="t" className="fc2-note" data-tone="warn">{'Truncated at 256 KiB; the end of the report is not shown.'}</p> : null}
        {r.redacted ? <p key="r" className="fc2-note">{'Lines the information barrier restricts were withheld.'}</p> : null}
        <pre key="p" className="fc2-report" tabIndex={0} aria-label="Investigation report">{r.content}</pre>
      </>}
    </ScreenState>
  </section>
}

const UNSETTLED: ReadonlySet<string | null> = new Set(['bad', 'warn'])

/** Served unit actions that render in their stage panel (AI Verification, Merge Gate), not in the owner bar. */
const IN_STAGE_PANEL: ReadonlySet<string> = new Set(STAGE_ACTION_KINDS)

/** The item's served sentence and context, each once (a retry's served `context` can repeat its `sentence`). */
const itemText = (item: InboxItemV2): string => [...new Set([item.sentence, item.context].filter(Boolean))].join(' ')

/** The owner bar's text: the item's (unless a being-handled unit has actions, DESIGN V3), else "Nothing needed from you". */
function barText(item: InboxItemV2 | undefined, acts: readonly ActionV2[], tone: string | null): string {
  if (item && (item.needs_you || acts.length === 0)) return itemText(item)
  return acts.length === 0 && !UNSETTLED.has(tone) ? 'Nothing needed from you' : ''
}

/**
 * Sticky owner bar: a needs-you item's sentence and its actions (and `Reply in chat` for a blocked card); for a
 * being-handled unit its served actions only (a disabled one carries its `disabled_reason`, DESIGN V3), else its
 * sentence; with neither, "Nothing needed from you" unless the served tone is `bad`/`warn` (a rejected unit without an
 * action is not settled); else no bar.
 */
function ActionBar({ ctx, actions, item, tone }: { ctx: PluginContext; actions: readonly ActionV2[]; item: InboxItemV2 | undefined; tone: string | null }) {
  const acts = actions.filter(a => !IN_STAGE_PANEL.has(a.kind))
  const reply = item?.needs_you === true && item.kind === 'reply_blocked'
  const text = barText(item, acts, tone)
  if (!text && acts.length === 0 && !reply) return null
  return <div className="fc2-actbar" role="region" aria-label="Owner action">
    {text ? <p key="t" className="fc2-actbar-text">{text}</p> : null}
    {acts.length > 0 ? <Actions key="a" ctx={ctx} actions={acts} /> : null}
    {reply ? <ReplyInChat key="r" ctx={ctx} item={item} /> : null}
  </div>
}

function NotHere({ title, go }: { title: string; go: Go }) {
  return <div className="fc2-calm" data-empty="not-found" role="status">
    <h3 key="h" className="fc2-calm-title">{title}</h3>
    <button key="b" type="button" className="fc2-link" data-action="back-to-work" onClick={() => go({ ws: null, unit: null, stage: null })}>{'Back to Work'}</button>
  </div>
}

function Breadcrumb({ detail, unit, go }: { detail: WorkstreamDetailResponse; unit: UnitDetailV2 | null; go: Go }) {
  return <nav className="fc2-bc" aria-label="Breadcrumb">
    <button key="w" type="button" className="fc2-link" data-action="crumb-work" onClick={() => go({ ws: null, unit: null, stage: null })}>{'Work'}</button>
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

const INVESTIGATE = 'investigate'

function UnitsSection({ detail, go, labels }: { detail: WorkstreamDetailResponse; go: Go; labels: readonly string[] }) {
  if (detail.units.length === 0) return detail.mode === INVESTIGATE ? null : <p className="fc2-help">{noUnitsCopy(detail.framing)}</p>
  return <section className="fc2-sec" aria-labelledby="fc2-units-h" data-section="units">
    <h3 key="h" id="fc2-units-h" className="fc2-sec-head">{'Units'}</h3>
    <ul key="l" className="fc2-units">{detail.units.map(u => <UnitRow key={u.key} unit={u} labels={labels} onOpen={() => go({ unit: u.key, stage: null })} />)}</ul>
  </section>
}

/** Workstream level: an investigation's report, then its units. */
function WorkstreamSections({ ctx, detail, go, labels }: { ctx: PluginContext; detail: WorkstreamDetailResponse; go: Go; labels: readonly string[] }) {
  return <>
    {detail.mode === INVESTIGATE ? <Report key="report" ctx={ctx} ws={detail.workstream} /> : null}
    <UnitsSection key="units" detail={detail} go={go} labels={labels} />
  </>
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
      ? <WorkstreamSections key="ws" ctx={ctx} detail={detail} go={go} labels={unitStageLabels(taxonomy)} />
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

