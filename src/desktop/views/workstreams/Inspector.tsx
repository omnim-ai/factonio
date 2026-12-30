// The routed Unit Inspector (`?tab=work&ws=<ws>[&unit=<key>][&stage=<stage>]`, `GET /v2/workstreams/{ws}`). With a served
// `work_view`: every pending decision first, then on a Workstream its Units and Define / Design (`ViewWorkstream`), on a Unit
// its four stages, rounds and Retry assessment (`ViewUnit`). Without one (an older server), said plainly: breadcrumb,
// header, the owner action block, merged recap line, the stepper (Define, Design, then the unit's stages, with a served
// Retry assessment before the Merge Gate) and its panel, an investigation's report, rounds history and unit decisions.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent, ReactNode } from 'react'
import { actionId, isOwnerGate, useActionExecutor } from '../../api/actions'
import { useCiClock } from '../../api/ciRefresh'
import { useStatusQuery, useV2Query } from '../../api/live'
import { RETRY_KIND, RETRY_STAGE } from '../../api/routes'
import { useEffect, useState } from '../../api/runtime'
import type { CiClock } from '../../api/ciRefresh'
import { getReport, hasCapability, parseV2Error, refreshWorkstream, v2Key } from '../../api/v2'
import type { ReportResponse } from '../../api/v2'
import { useAnswerEnds } from '../../api/workerAnswer'
import { Badge, pausedGlyph } from '../../components/Badge'
import { CapabilityGate } from '../../components/Capability'
import { CiHerald, ciDerived, ciView, compactWord, useManualRefresh, useServedGates } from '../../components/CiEvidence'
import type { CiView } from '../../components/CiEvidence'
import { ScreenState } from '../../components/ScreenState'
import { FramingGlyph, StateGlyph, UNCONFIRMED, gateWord, hintOf, legacyFramingStatus } from '../../components/Spine'
import { shortSha } from '../../pure/formatters'
import type { ActionV2, FramingStepV2, InboxItemV2, StageV2, TaxonomyResponse, UnitDetailV2, WorkUnitRefV2, WorkViewV2, WorkstreamDetailResponse } from '../../types/api.generated'
import { DepartedQuestions } from '../directives/DecisionCard'
import { useGlobalInbox } from '../inbox/data'
import { LaneGlyph } from '../inbox/InboxItem'
import { InterventionCard } from '../inbox/InterventionCard'
import { RejectionChoice, besideChoice, isDismissed, pairOf, rejectionChoice } from '../inbox/RejectionChoice'
import { UnitDecisionPages } from '../rail/Decisions'
import { framingStepsOf } from '../rail/railData'
import { AuditLink } from '../rail/NavLink'
import { RETRY_NAME, servedRetryDetail } from '../rail/RetryStage'
import { WorkstreamMenu } from '../rail/WorkstreamMenu'
import { shortAge } from '../inbox/text'
import { useStatusLabels } from '../work/data'
import type { Place } from '../work/visits'
import { ReadNotes, RetryRead, heldQuery } from '../work/ReadNotes'
import type { Read } from '../work/ReadNotes'
import { PendingDecisions, QuietItems, useWorkstreamAsks } from '../work/PendingDecisions'
import type { WorkstreamAsks } from '../work/PendingDecisions'
import { useTaxonomy, useWorkstreamDetail } from './data'
import { OwnerGates, isGateItem } from './OwnerGates'
import { PauseBlock, PauseButton, PauseDetails, PausedNote, usePausePanel } from './PauseSummary'
import type { PausePanel } from './PauseSummary'
import type { Go, WsRoute } from './route'
import { DECISION_KIND, RetryDecisionBlock, useRecordedResult } from './RetryDecision'
import { RetryStepGlyph, RetryStepSub, retryHistory } from './RetryPanel'
import { RoundsHistory } from './Rounds'
import { SpecialistReviews } from './SpecialistReviews'
import { Actions, FramingSub, STAGE_ACTION_KINDS, StagePanel, stageSub } from './StagePanels'
import { ChangeLink, INVESTIGATE, UnitsSection } from './Units'
import { AllRounds, RetryFindings, StageNote, UnitMeta, WaitLines } from './UnitFacts'
import { byUnitKey } from './UnitRow'
import { WorkUnits } from './WorkUnits'
import { BeforeBuild } from './BeforeBuild'
import type { Keep } from '../../components/Disclosure'

interface Step { readonly stage: string; readonly label: string; readonly reached: boolean; readonly glyph: ReactNode; readonly sub: ReactNode }

const QUIET: ReadonlySet<string> = new Set(['pending', 'skipped'])
const PHASES = [['define', 'Define'], ['design', 'Design']] as const

/** The served Define and Design steps; an older gateway's from its `framing` codes and cards (the word only). */
function framingOf(detail: WorkstreamDetailResponse): readonly FramingStepV2[] {
  const served = framingStepsOf(detail)
  if (served !== null) return served
  return PHASES.map(([phase, label]) => ({
    phase, label, status: legacyFramingStatus(detail.framing[phase]) as FramingStepV2['status'], latest: null, need: null, arena_count: 0,
    card_count: (detail.framing_cards ?? []).filter(c => c.phase === phase).length, wall_seconds: null, started_ms: null, ended_ms: null,
  }))
}

/** The served Retry assessment step, when the unit serves one. */
function retryStep(unit: UnitDetailV2 | null): Step[] {
  const r = unit === null ? null : servedRetryDetail(unit)
  if (r === null) return []
  return [{ stage: RETRY_STAGE, label: RETRY_NAME, reached: !QUIET.has(r.status), sub: <RetryStepSub r={r} />, glyph: <RetryStepGlyph r={r} /> }]
}

/** Define, Design, then the unit's served `stage_flow` (oldest → newest), a served Retry assessment before the Merge
 * Gate. */
function stepsOf(framing: readonly FramingStepV2[], unit: UnitDetailV2 | null, ci: CiView | null, taxonomy: TaxonomyResponse | undefined): Step[] {
  const gate = (s: StageV2) => (s.stage === 'merge_gate' && unit !== null ? gateWord(unit, s.status, taxonomy) : null)
  // Historical CI evidence: the Merge Gate step is a static ring, `Unconfirmed` (never running or a verdict).
  const old = (s: StageV2) => s.stage === 'merge_gate' && ci?.historical === true
  return [
    ...framing.map(s => ({ stage: s.phase, label: s.label, reached: !QUIET.has(s.status), sub: <FramingSub step={s} />,
      glyph: <span className="fc2-spine"><FramingGlyph status={s.status} /></span> })),
    ...(unit?.stage_flow ?? []).flatMap(s => [
      ...(s.stage === 'merge_gate' ? retryStep(unit) : []),
      { stage: s.stage, label: s.label, reached: !QUIET.has(s.status), sub: old(s) ? 'Unconfirmed' : stageSub(s, hintOf(unit ?? {}, s.stage), gate(s)),
        glyph: <span className="fc2-spine"><StateGlyph state={old(s) ? 'pending' : s.status} hint={old(s) ? UNCONFIRMED : hintOf(unit ?? {}, s.stage)} /></span> },
    ]),
  ]
}

/** The step a unit features: its served Retry assessment while that is what it waits on, else `featured_stage`. */
const featuredOf = (unit: UnitDetailV2 | null): string | undefined =>
  (unit === null ? undefined : servedRetryDetail(unit)?.featured === true ? RETRY_STAGE : unit.featured_stage)

/** The routed stage when it exists here; else the served `featured_stage`; else the last step reached; else Define. */
function selectedStage(steps: readonly Step[], routed: string | null, featured: string | undefined): string {
  for (const want of [routed, featured]) if (want != null && steps.some(s => s.stage === want)) return want
  return steps.filter(s => s.reached).at(-1)?.stage ?? 'define'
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
      {s.glyph}
      <span key="n" className="fc2-step-name">{s.label}</span>
      <span key="s" className="fc2-step-sub">{s.sub}</span>
    </button>)}
  </div>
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

/** Served unit actions that render in their stage panel (AI Verification, Merge Gate), not in the action block. */
const IN_STAGE_PANEL: ReadonlySet<string> = new Set(STAGE_ACTION_KINDS)

/** An item's served `lane` and `lane_reason`, when this gateway serves them. */
const laneOf = (item: InboxItemV2 | undefined): string | undefined => {
  const lane = (item as { lane?: unknown } | undefined)?.lane
  return typeof lane === 'string' ? lane : undefined
}
const laneReason = (item: InboxItemV2 | undefined): string | null => {
  const reason = (item as { lane_reason?: unknown } | undefined)?.lane_reason
  return typeof reason === 'string' && reason.trim() !== '' ? reason : null
}

interface ActProps { keep: Keep; ctx: PluginContext; actions: readonly ActionV2[]; item: InboxItemV2 | undefined; tone: string | null; onReviews: () => void
  /** The Unit's built-in checks' rejection, which may not be its shown `item`: its choice sits beside its Countersign. */
  check: InboxItemV2 | undefined }

const ToReviews = ({ onReviews }: { onReviews: () => void }) =>
  <button type="button" className="fc2-link" data-action="open-specialist-reviews" onClick={onReviews}>{'Go to Specialist reviews'}</button>

/** The unit's served actions, the built-in checks' choice paired with its Countersign alone. */
function CheckActs({ ctx, check, acts }: { ctx: PluginContext; check: InboxItemV2 | undefined; acts: readonly ActionV2[] }) {
  const [pair, rest] = pairOf(check, acts)
  return <>
    <RejectionChoice key="pair" ctx={ctx} item={check}>{pair.length > 0 ? <Actions ctx={ctx} actions={pair} /> : null}</RejectionChoice>
    {rest.length > 0 ? <Actions key="rest" ctx={ctx} actions={rest} /> : null}
  </>
}

/** A dismissed rejection's stamp and standing: the built-in checks' beside its undo here; a specialist's leads to its own. */
function DismissedAct({ ctx, item, acts, check, onReviews }: Omit<ActProps, 'actions' | 'tone' | 'item' | 'keep'> & { item: InboxItemV2; acts: readonly ActionV2[] }) {
  return <div className="fc2-insp-act" data-lane={laneOf(item)} role="region" aria-label="Owner action">
    {item === check ? null : <p key="s">{[item.lane_reason, item.sentence].filter(Boolean).join(' ')}</p>}
    {item === check ? null : <ToReviews key="g" onReviews={onReviews} />}
    <CheckActs key="c" ctx={ctx} check={check} acts={acts} />
  </div>
}

/** Not needed from you: a maintenance item's reason, then its served actions without emphasis (a disabled one shows its
 * served reason), else a being-handled item's sentence. */
function QuietAct({ ctx, item, acts }: { ctx: PluginContext; item: InboxItemV2 | undefined; acts: readonly ActionV2[] }) {
  const reason = laneReason(item)
  return <div className="fc2-insp-act" data-lane={laneOf(item)} role="region" aria-label="Owner action">
    {reason === null || item === undefined ? null : <p key="r" className="fc2-lane-reason"><LaneGlyph key="g" item={item} /><span key="t">{reason}</span></p>}
    {acts.length === 0 && item !== undefined && item.sentence !== reason ? <p key="s">{item.sentence}</p> : null}
    {acts.length > 0 ? <Actions key="a" ctx={ctx} actions={acts} /> : null}
  </div>
}

/** A needs-you item: a specialist rejection's pointer, else its intervention card with the unit's served actions, then
 * the built-in rejection it is not, with its own choice and Countersign. */
function NeedsAct({ ctx, item, acts, check, onReviews, keep }: Omit<ActProps, 'actions' | 'tone' | 'item'> & { item: InboxItemV2; acts: readonly ActionV2[] }) {
  if (item.kind === SPECIALIST_KIND) return <ReviewsPointer ctx={ctx} item={item} acts={acts} check={check} onReviews={onReviews} />
  // A blocked card's own served action (`Check again`) is the shown item's, not the unit's.
  const own = (it: InboxItemV2) => (it.kind === 'reply_blocked' ? it.actions.filter(a => !acts.some(b => actionId(b) === actionId(a))) : [])
  const apart = item !== check && rejectionChoice(check) !== null
  const signs = apart ? acts.filter(a => a.kind === 'countersign') : []
  return <div className="fc2-insp-act" data-lane="needs_you" role="region" aria-label="Owner action">
    <InterventionCard key={item.id} keep={keep} ctx={ctx} item={item} variant="insp" actions={it => [...acts.filter(a => !signs.includes(a)), ...own(it)]} />
    {apart ? <RejectionChoice key="check" ctx={ctx} item={check}>{signs.length > 0 ? <Actions ctx={ctx} actions={signs} /> : null}</RejectionChoice> : null}
  </div>
}

/**
 * The owner action block under the header: a needs-you item's intervention card with the unit's served actions; else
 * `QuietAct`; with neither item nor action, "Nothing needed from you" unless the served tone is `bad`/`warn` (a
 * rejected unit without an action is not settled).
 */
function ActionBlock({ ctx, actions, item, tone, onReviews, check, keep }: ActProps) {
  const acts = besideChoice(check, actions.filter(a => !IN_STAGE_PANEL.has(a.kind)))
  if (item?.needs_you === true) return <NeedsAct keep={keep} ctx={ctx} item={item} acts={acts} check={check} onReviews={onReviews} />
  if (item !== undefined && isDismissed(item)) return <DismissedAct ctx={ctx} item={item} acts={acts} check={check} onReviews={onReviews} />
  if (item !== undefined || acts.length > 0) return <QuietAct ctx={ctx} item={item} acts={acts} />
  return UNSETTLED.has(tone) ? null : <p className="fc2-insp-calm">{'Nothing needed from you'}</p>
}

const SPECIALIST_KIND = 'specialist_rejection'

/**
 * A failing specialist review needs you: its countersign lives in `Specialist reviews`, so the block shows the served
 * sentence (with an open choice, what failed and what dismissing does) and leads there (never a second filled button),
 * then any other served unit action, the built-in checks' with their own choice.
 */
function ReviewsPointer({ ctx, item, acts, check, onReviews }: { ctx: PluginContext; item: InboxItemV2; acts: readonly ActionV2[]; check: InboxItemV2 | undefined; onReviews: () => void }) {
  const effect = rejectionChoice(item)?.action.consequence_label
  return <div className="fc2-insp-act" data-lane="needs_you" role="region" aria-label="Owner action">
    <p key="t">{effect === undefined ? item.sentence : item.context ?? item.sentence}</p>
    {effect === undefined ? null : <p key="e" className="fc2-help">{effect}</p>}
    <ToReviews key="g" onReviews={onReviews} />
    <CheckActs key="a" ctx={ctx} check={check} acts={acts} />
  </div>
}

interface UnitActionProps { ctx: PluginContext; detail: WorkstreamDetailResponse; unit: UnitDetailV2 | null; item: InboxItemV2 | undefined
  retry: InboxItemV2 | undefined; check: InboxItemV2 | undefined; onReviews: () => void; keep: Keep
  /** An owner gate above already needs you, or what does is not read: the block never says that nothing is needed. */
  gated: boolean }

/** A unit's served actions without its owner gates (`OwnerGates` shows those). */
const ungated = (unit: UnitDetailV2 | null): ActionV2[] => (unit === null ? [] : unit.actions.filter(a => !isOwnerGate(a)))

/** The action block of a unit (its served actions; a Retry-limit decision, served on the unit or needing you in the
 * inbox (`retry`): its own block, whatever the inbox read's state) or of a workstream (whose served actions live in
 * the Design step). */
function UnitAction({ ctx, detail, unit, item, retry, check, onReviews, gated, keep }: UnitActionProps) {
  const recorded = useRecordedResult(ctx, unit) !== null  // a decision recorded here keeps its result
  const acts = ungated(unit)
  if (unit !== null && (recorded || retry?.needs_you === true || unit.actions.some(a => a.kind === DECISION_KIND))) {
    return <RetryDecisionBlock keep={keep} ctx={ctx} item={retry} unit={unit} actions={acts.filter(a => !IN_STAGE_PANEL.has(a.kind))} />
  }
  return <ActionBlock keep={keep} ctx={ctx} actions={acts} item={item} tone={gated ? 'warn' : (unit ?? detail).tone} check={check} onReviews={onReviews} />
}

/** A design awaiting approval: its decision lives in the Design step; elsewhere the block points there. */
function DesignPointer({ item, stage, go }: { item: InboxItemV2 | undefined; stage: string; go: Go }) {
  if (stage === 'design') return null
  return <div className="fc2-insp-act" data-lane="needs_you" role="region" aria-label="Owner action">
    {item === undefined ? null : <p key="t">{item.sentence}</p>}
    <button key="d" type="button" className="fc2-link" data-action="open-design" onClick={() => go({ stage: 'design' })}>{'Open the Design step'}</button>
  </div>
}

function NotHere({ title, go, up = false }: { title: string; go: Go; up?: boolean }) {
  return <div className="fc2-calm" data-empty="not-found" role="status">
    <h3 key="h" className="fc2-calm-title">{title}</h3>
    {up ? <button key="u" type="button" className="fc2-link" data-action="crumb-ws" onClick={() => go({ unit: null, stage: null })}>{'Open the Workstream'}</button> : null}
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

const CLOSED_STATES: ReadonlySet<unknown> = new Set(['merged', 'closed'])

/** The served Change lifecycle word, when this gateway serves one and it is `merged` or `closed`. */
function ChangeState({ unit }: { unit: UnitDetailV2 }) {
  const state = (unit.change as { state?: unknown } | null)?.state
  return CLOSED_STATES.has(state) ? <span className="fc2-change-state">{String(state)}</span> : null
}

interface HeaderProps { ctx: PluginContext; detail: WorkstreamDetailResponse; repo: string | null; unit: UnitDetailV2 | null; panel: PausePanel; ci: CiView | null; view: WorkViewV2 | null }

/** The entry of a started Unit in `view`. */
const unitRef = (view: WorkViewV2, key: string): WorkUnitRefV2 | undefined => [...view.open, ...view.done].find(u => u.key === key)

const RepoName = ({ detail }: { detail: WorkstreamDetailResponse }) => <span className="fc2-help">{detail.repo ?? 'No repository'}</span>

/** Its age, and what the server cannot confirm about it, in the words of its row. */
const ViewFacts = ({ detail, view }: { detail: WorkstreamDetailResponse; view: WorkViewV2 }) => <>
  {detail.created_ms === null ? null : <span key="age" className="fc2-help"><span className="fc2-sr-only">{'Age '}</span>{shortAge(detail.created_ms)}</span>}
  {view.uncertain === null ? null : <span key="u" className="fc2-help" data-part="uncertain">{view.uncertain}</span>}
</>

/** Workstream: badge, repo, audit link, `Pause` and the workstream menu. */
function WorkstreamMeta({ ctx, detail, repo, panel, view }: Omit<HeaderProps, 'unit' | 'ci'>) {
  const label = useStatusLabels(ctx, repo)(detail)
  return <div className="fc2-insp-meta">
    <Badge key="b" tone={detail.tone} glyph={pausedGlyph(detail.paused)}>{label}</Badge>
    <RepoName key="r" detail={detail} />
    {view === null ? null : <ViewFacts key="f" detail={detail} view={view} />}
    <AuditLink key="a" count={detail.audit_count} workstream={detail.workstream} />
    <PauseButton key="p" ctx={ctx} detail={detail} panel={panel} />
    <WorkstreamMenu key={`menu:${detail.workstream}`} ctx={ctx} ws={detail} inWorkstreams onPause={panel.open} />
  </div>
}

/** Unit: its status in the words of its row in `view` (an older server: its badge) (and, beside it, the served `Paused` workstream status while paused), change (and its served `merged` /
 * `closed` state), repo. */
function UnitHead({ ctx, detail, unit, ci, view }: Omit<HeaderProps, 'unit' | 'repo' | 'panel'> & { unit: UnitDetailV2 }) {
  const row = view === null ? undefined : unitRef(view, unit.key)
  return <div className="fc2-insp-meta">
    <Badge key="b" tone={ci?.word != null && ciDerived(unit) ? 'warn' : unit.tone ?? 'muted'}>{compactWord(unit, ci, row?.status_label ?? unit.badge)}</Badge>
    {detail.paused === true ? <Badge key="p" tone={detail.tone} glyph="pause">{detail.status_label}</Badge> : null}
    <ChangeLink key="c" ctx={ctx} unit={unit} />
    <ChangeState key="cs" unit={unit} />
    <CiHerald key="ci" ctx={ctx} workstream={detail.workstream} unit={unit} view={ci} />
    {view === null ? null : <UnitMeta key="f" unit={unit} />}
    <RepoName key="r" detail={detail} />
  </div>
}

const Header = ({ unit, ...p }: HeaderProps) => <header className="fc2-view-head fc2-insp-head">
  <h2 key="t" className="fc2-view-title">{unit?.title ?? p.detail.title}</h2>
  {unit === null ? <WorkstreamMeta key="m" {...p} /> : <UnitHead key="u" {...p} unit={unit} />}
</header>

/** Under the header: the workstream's pause block, or on a unit of a paused workstream the note leading to it. */
function PauseArea({ ctx, detail, unit, panel, place, go }: { ctx: PluginContext; detail: WorkstreamDetailResponse; unit: UnitDetailV2 | null; panel: PausePanel; place: Place; go: Go }) {
  const taxonomy = useTaxonomy(ctx)
  if (unit === null) return <PauseBlock ctx={ctx} detail={detail} panel={panel} taxonomy={taxonomy} />
  const toSummary = () => { place.aim(); panel.toHead(); go({ unit: null, stage: null }) }
  return detail.paused === true ? <PausedNote onOpen={toSummary} /> : null
}

/** `‹ <Workstream>`: from a Unit back to where it was opened. */
const ToWorkstream = ({ title, go }: { title: string; go: Go }) => <nav className="fc2-bc" aria-label="Breadcrumb">
  <button type="button" className="fc2-link fc2-bc-up" data-action="crumb-ws" title={title} onClick={() => go({ unit: null, stage: null })}><span key="a" aria-hidden="true">{'\u2039 '}</span>{title}</button>
</nav>

interface ContentProps { ctx: PluginContext; detail: WorkstreamDetailResponse; route: WsRoute; go: Go }
/** What the view keeps for a detail while another one is shown, and whether its read is good and at rest. */
interface Kept { readonly place: Place; readonly panel: PausePanel; readonly settled: boolean }

/** Workstream level: an investigation's report, then its units. */
function WorkstreamSections({ ctx, detail, go, keep }: Omit<ContentProps, 'route'> & { keep: Keep }) {
  const taxonomy = useTaxonomy(ctx)
  return <>
    {detail.mode === INVESTIGATE ? <Report key="report" ctx={ctx} ws={detail.workstream} /> : null}
    <UnitsSection key="units" keep={keep} ctx={ctx} detail={detail} go={go} taxonomy={taxonomy} />
  </>
}

interface StagesProps { keep: Keep; ctx: PluginContext; detail: WorkstreamDetailResponse; unit: UnitDetailV2 | null; go: Go; steps: readonly Step[]; stage: string
  framing: readonly FramingStepV2[]; designItem: InboxItemV2 | undefined
  /** The Merge Gate's manual refresh is offered beside the Change instead. */
  refreshAbove?: boolean }

/** The stepper and the selected stage panel for every unit state; a merged unit adds its recap line above. */
function Stages({ ctx, detail, unit, go, steps, stage, framing, designItem, refreshAbove = false, keep }: StagesProps) {
  return <>
    {unit !== null && unit.state === 'merged' ? <Recap key="recap" ctx={ctx} unit={unit} /> : null}
    <Stepper key="steps" steps={steps} stage={stage} go={go} />
    <StagePanel key="panel" keep={keep} ctx={ctx} detail={detail} unit={unit} stage={stage} title={steps.find(s => s.stage === stage)?.label ?? ''} framing={framing} designItem={designItem} refreshAbove={refreshAbove} />
  </>
}

/** `Specialist reviews` (when the backend serves the capability and the unit a review), History, then decisions. */
function UnitSections({ ctx, detail, unit, jump, rejection, keep, children }: { children?: ReactNode; keep: Place; ctx: PluginContext; detail: WorkstreamDetailResponse; unit: UnitDetailV2; jump: number; rejection: InboxItemV2 | undefined }) {
  const served = hasCapability(useStatusQuery(ctx).status.data, 'specialist_reviewers')
  const review = served ? unit.specialist_review ?? null : null
  return <>
    {review === null ? null : <SpecialistReviews key="sr" keep={keep} ctx={ctx} review={review} unit={unit} workstream={detail.workstream} repo={detail.repo} item={rejection} focus={jump} link={keep.link?.section === 'specialist_reviews' ? keep.link : null} />}
    {children ?? <RoundsHistory key="hist" rounds={unit.rounds} entry={retryHistory(unit)} />}
    <UnitDecisions key="dec" ctx={ctx} ws={detail.workstream} unit={unit} />
  </>
}

/**
 * The Define / Design steps and the design decision: a workstream whose design awaits approval keeps its decision
 * (served workstream actions) in the Design step; its item is the Design step's served need, else the workstream's own
 * design approval.
 */
function designOf(detail: WorkstreamDetailResponse, unit: UnitDetailV2 | null, items: readonly InboxItemV2[], item: InboxItemV2 | undefined) {
  const framing = framingOf(detail)
  const design = framing.find(s => s.phase === 'design')
  const awaiting = unit === null && design?.status === 'awaiting'
  const needId = design?.need?.item_id
  const designItem = (needId === undefined ? undefined : items.find(i => i.id === needId)) ?? (awaiting && item?.kind === 'approve_design' ? item : undefined)
  return { framing, awaiting, designItem }
}

/** The decisions a workstream lists at once, whichever Unit each is on; a design's stays in the Design step. */
const listedOf = (asks: WorkstreamAsks, awaiting: boolean, designItem: InboxItemV2 | undefined): readonly InboxItemV2[] =>
  asks.listed.filter(i => !(awaiting && i.kind === 'approve_design' && i === designItem))

/** Whether the workstream's own first item has the action block: not beside the list of decisions, nor a design's pointer. */
const blockShown = (asks: WorkstreamAsks, awaiting: boolean): boolean => !awaiting && asks.listed.length + asks.ends.length === 0

interface AskProps extends Omit<UnitActionProps, 'gated'> {
  asks: WorkstreamAsks; gates: readonly InboxItemV2[]; awaiting: boolean; designItem: InboxItemV2 | undefined; stage: string; go: Go }

/** Whether the Inbox is still to answer a workstream, and whether it cannot say now that nothing is needed (`ReadNotes` says
 * why); a Unit's own served tone speaks for it while the first read loads. */
function asksRead({ inbox, enabled, paused }: ReturnType<typeof useGlobalInbox>, unit: UnitDetailV2 | null): { loading: boolean; unsure: boolean } {
  const loading = enabled && unit === null && inbox.data === undefined && !inbox.isError
  return { loading, unsure: loading || (enabled && (inbox.isError || paused)) }
}

/** What is asked of the owner: on a workstream every decision it waits for, whichever Unit it is on (a design's stays in
 * the Design step); else its owner gates and its one action block. */
function AskArea({ asks, gates, awaiting, designItem, stage, go, ...act }: AskProps) {
  const { ctx, detail, unit, keep } = act
  const inbox = useGlobalInbox(ctx)
  const pointer = awaiting ? <DesignPointer key="design" item={designItem} stage={stage} go={go} /> : null
  if (unit === null && asks.listed.length + asks.ends.length > 0) {
    const unlisted = detail.actions.filter(a => !gates.some(g => g.actions.some(b => actionId(b) === actionId(a))))
    return <>
      <PendingDecisions key="asks" keep={keep} ctx={ctx} detail={detail} asks={asks} go={go} />
      <OwnerGates key="gates" ctx={ctx} items={[]} actions={unlisted} />
      {pointer}
    </>
  }
  const { loading, unsure } = asksRead(inbox, unit)
  return <>
    {loading ? <ScreenState key="unread" query={inbox.inbox}>{() => null}</ScreenState> : null}
    <OwnerGates key="gates" keep={keep} ctx={ctx} items={gates} actions={(unit ?? detail).actions} />
    {pointer ?? <UnitAction key="act" {...act} gated={unsure || gates.length > 0} />}
  </>
}

/** The detail of an older server, which serves no `work_view`. */
function LimitedContent({ ctx, detail, route, go, clock, place, panel }: ContentProps & Kept & { clock: CiClock }) {
  const unit = detail.units.find(u => u.key === route.unit) ?? null
  const ci = ciView(unit, clock, useManualRefresh(ctx, detail.workstream, unit))
  const taxonomy = useTaxonomy(ctx)
  // Counts `Go to Specialist reviews` presses: each one scrolls to and focuses the section.
  const [jump, setJump] = useState(0)
  const items = useGlobalInbox(ctx).inbox.data?.items ?? []
  const every = useWorkstreamAsks(ctx, detail.workstream)
  // The unit's served need names its item; else its first item in the served order. An owner gate has its own card.
  const here = items.filter(i => i.workstream === detail.workstream && i.unit_key === (unit === null ? null : unit.key))
  const gates = here.filter(isGateItem)
  const others = [...items.filter(i => unit?.need != null && i.id === unit.need.item_id), ...here]
  const item = others.find(i => !isGateItem(i))
  const unitItem = (kind: string) => (unit === null ? undefined : items.find(i => i.kind === kind && i.workstream === detail.workstream && i.unit_key === unit.key))
  const { framing, awaiting, designItem } = designOf(detail, unit, items, item)
  const asks = { ...every, listed: listedOf(every, awaiting, designItem) }
  const steps = stepsOf(framing, unit, ci, taxonomy)
  const stage = selectedStage(steps, route.stage, featuredOf(unit))
  return <>
    <p key="lim" className="fc2-help" role="status" data-part="limited">{'Limited view. Decisions by Unit, planned Units and why a Unit waits need a newer Factonio backend.'}</p>
    <Breadcrumb key="bc" detail={detail} unit={unit} go={go} />
    <Header key="h" ctx={ctx} detail={detail} repo={route.repo} unit={unit} panel={panel} ci={ci} view={null} />
    <PauseArea key="pause" ctx={ctx} detail={detail} unit={unit} panel={panel} place={place} go={go} />
    <AskArea key="act" keep={place} ctx={ctx} detail={detail} unit={unit} asks={asks} gates={gates} item={item} retry={unitItem(RETRY_KIND)} check={unitItem('review_rejection')}
      onReviews={() => setJump(n => n + 1)} awaiting={awaiting} designItem={designItem} stage={stage} go={go} />
    {unit === null ? <PauseDetails key="held" ctx={ctx} detail={detail} taxonomy={taxonomy} /> : null}
    <Stages key="stages" keep={place} ctx={ctx} detail={detail} unit={unit} go={go} steps={steps} stage={stage} framing={framing} designItem={designItem} />
    {unit === null
      ? <><QuietItems key="quiet" items={asks.quiet.filter(i => i !== item || !blockShown(asks, awaiting))} route={route} /><WorkstreamSections key="ws" keep={place} ctx={ctx} detail={detail} go={go} /></>
      : <UnitSections key="unit" keep={place} ctx={ctx} detail={detail} unit={unit} jump={jump} rejection={unitItem(SPECIALIST_KIND)} />}
  </>
}

const STAGE_SET: ReadonlySet<string> = new Set([...STAGE_ACTION_KINDS, DECISION_KIND])
const idsOf = (actions: readonly ActionV2[]): ReadonlySet<string> => new Set(actions.map(actionId))
/** `actions` without what the cards of `items` already offer. */
function unoffered(actions: readonly ActionV2[], items: readonly InboxItemV2[]): readonly ActionV2[] {
  const offered = idsOf(items.flatMap(i => i.actions))
  return actions.filter(a => !offered.has(actionId(a)))
}

/** Whether this detail asks for a decision (`needs`: its inbox item ids) that a current Inbox does not list and nobody decided here. */
function useUnlisted(ctx: PluginContext, ws: string, needs: readonly (string | undefined)[], settled: boolean): boolean {
  const { inbox, paused } = useGlobalInbox(ctx)
  const executor = useActionExecutor(ctx)
  const ends = useAnswerEnds(ctx)
  if (!settled || paused || inbox.data === undefined || inbox.isError || inbox.isFetching === true) return false
  const known = new Set(inbox.data.items.map(i => i.id))
  return needs.some(id => id !== undefined && !known.has(id) && !executor.decided(id) && executor.left(id, v2Key('workstream', ws)) === null && ends.get(id) === null)
}

const Unlisted = ({ onRetry }: { onRetry: () => void }) => <div className="fc2-note fc2-read-note" role="status" data-part="unlisted">
  <span key="t">{'This detail asks for a decision that the Inbox does not show.'}</span><RetryRead key="r" reads={['detail', 'inbox']} onRetry={onRetry} />
</div>

interface ViewProps extends ContentProps, Kept { clock: CiClock; view: WorkViewV2; onRetry: () => void }

/** The state of the reads behind what is asked: still loading, or unable to say that nothing is. */
function useAskState(ctx: PluginContext, unit: UnitDetailV2 | null, unlisted: boolean) {
  const inbox = useGlobalInbox(ctx)
  const { loading, unsure } = asksRead(inbox, unit)
  return { unread: loading ? <ScreenState key="unread" query={inbox.inbox}>{() => null}</ScreenState> : null, unsure: unsure || unlisted }
}

/** A Workstream: every decision it waits for, its Units, then Define and Design. */
function ViewWorkstream({ ctx, detail, route, go, clock, view, place, panel, settled, onRetry }: ViewProps) {
  const taxonomy = useTaxonomy(ctx)
  const asks = useWorkstreamAsks(ctx, detail.workstream)
  const steps = framingOf(detail)
  const unlisted = useUnlisted(ctx, detail.workstream, [...detail.units, ...steps].map(u => u.need?.item_id), settled)
  const { unread, unsure } = useAskState(ctx, null, unlisted)
  const rest = unoffered(detail.actions, asks.listed)
  const asked = asks.listed.length + asks.ends.length > 0
  const calm = !asked && !unsure && asks.quiet.length === 0 && !rest.some(a => a.enabled) && !UNSETTLED.has(detail.tone)
  return <>
    <Header key="h" ctx={ctx} detail={detail} repo={route.repo} unit={null} panel={panel} ci={null} view={view} />
    <StageNote key="note" route={route} go={go} unit={null} stages={[]} />
    <PauseArea key="pause" ctx={ctx} detail={detail} unit={null} panel={panel} place={place} go={go} />
    {unlisted ? <Unlisted key="un" onRetry={onRetry} /> : null}
    {unread}
    {asked ? <PendingDecisions key="asks" keep={place} ctx={ctx} detail={detail} asks={asks} go={go} /> : null}
    <OwnerGates key="gates" ctx={ctx} items={[]} actions={rest} />
    {calm ? <p key="calm" className="fc2-insp-calm">{'Nothing needed from you'}</p> : null}
    <PauseDetails key="held" ctx={ctx} detail={detail} taxonomy={taxonomy} />
    {detail.mode === INVESTIGATE ? <Report key="report" ctx={ctx} ws={detail.workstream} /> : null}
    <WorkUnits key="units" ctx={ctx} view={view} detail={detail} go={go} clock={clock} place={place} />
    <BeforeBuild key="before" ctx={ctx} detail={detail} steps={steps} place={place} actions={rest} />
    <QuietItems key="quiet" items={asks.quiet} route={route} />
  </>
}

/** What a Unit asks of the owner: its own pending items only, then its served actions no item offers. */
function UnitAsks({ ctx, detail, unit, route, go, onReviews, unlisted, keep }: { keep: Keep; ctx: PluginContext; detail: WorkstreamDetailResponse; unit: UnitDetailV2; route: WsRoute; go: Go; onReviews: () => void; unlisted: boolean }) {
  const asks = useWorkstreamAsks(ctx, detail.workstream, unit.key)
  const items = useGlobalInbox(ctx).inbox.data?.items ?? []
  const { unread, unsure } = useAskState(ctx, unit, unlisted)
  const recorded = useRecordedResult(ctx, unit) !== null
  const listsRetry = asks.listed.some(i => i.kind === RETRY_KIND)
  const decides = !listsRetry && (recorded || unit.actions.some(a => a.kind === DECISION_KIND))
  const rest = unoffered(unit.actions, asks.listed)
  const [quiet, ...others] = asks.quiet
  const acts = rest.filter(a => !isOwnerGate(a) && !STAGE_SET.has(a.kind))
  const asked = asks.listed.length + asks.ends.length > 0
  const pointer = (item: InboxItemV2) => (item.kind === SPECIALIST_KIND && unit.specialist_review != null
    ? <ReviewsPointer ctx={ctx} item={item} acts={[]} check={undefined} onReviews={onReviews} /> : null)
  return <>
    {unread}
    {asked ? <PendingDecisions key="asks" keep={keep} ctx={ctx} detail={detail} asks={asks} go={go} within instead={pointer} /> : null}
    {decides ? <RetryDecisionBlock key="retry" keep={keep} ctx={ctx} item={items.find(i => i.kind === RETRY_KIND && i.workstream === detail.workstream && i.unit_key === unit.key)} unit={unit} actions={[]} /> : null}
    <OwnerGates key="gates" ctx={ctx} items={[]} actions={rest} />
    <ActionBlock key="act" keep={keep} ctx={ctx} actions={acts} item={quiet} tone={asked || decides || unsure ? 'warn' : unit.tone} check={asks.quiet.find(i => i.kind === 'review_rejection')} onReviews={onReviews} />
    <QuietItems key="quiet" items={others} route={route} />
  </>
}

/** The served manual `Refresh gate`, beside the Change it reads. */
function UnitRefresh({ ctx, unit }: { ctx: PluginContext; unit: UnitDetailV2 }) {
  const acts = unit.actions.filter(a => a.kind === 'refresh_gate')
  return acts.length === 0 ? null : <Actions ctx={ctx} actions={acts} />
}

/** One Unit: what it waits for, its four stages, every round, then what the Retry assessment found. */
function ViewUnit({ ctx, detail, route, go, clock, view, place, panel, settled, onRetry, unit }: ViewProps & { unit: UnitDetailV2 }) {
  const ci = ciView(unit, clock, useManualRefresh(ctx, detail.workstream, unit))
  const taxonomy = useTaxonomy(ctx)
  const [jump, setJump] = useState(0)
  const unlisted = useUnlisted(ctx, detail.workstream, [unit.need?.item_id], settled)
  const items = useGlobalInbox(ctx).inbox.data?.items ?? []
  const entry = unitRef(view, unit.key)
  const steps = stepsOf([], unit, ci, taxonomy).filter(s => s.stage !== RETRY_STAGE)
  const stage = selectedStage(steps, route.stage, unit.featured_stage)
  const rejection = items.find(i => i.kind === SPECIALIST_KIND && i.workstream === detail.workstream && i.unit_key === unit.key)
  return <>
    <ToWorkstream key="bc" title={detail.title} go={go} />
    <Header key="h" ctx={ctx} detail={detail} repo={route.repo} unit={unit} panel={panel} ci={ci} view={view} />
    <UnitRefresh key="refresh" ctx={ctx} unit={unit} />
    <WaitLines key="wait" ctx={ctx} unit={unit} entry={entry} units={byUnitKey(detail.units)} />
    <StageNote key="note" route={route} go={go} unit={unit} stages={steps.map(s => s.stage)} />
    <PauseArea key="pause" ctx={ctx} detail={detail} unit={unit} panel={panel} place={place} go={go} />
    {unlisted ? <Unlisted key="un" onRetry={onRetry} /> : null}
    <UnitAsks key="asks" keep={place} ctx={ctx} detail={detail} unit={unit} route={route} go={go} onReviews={() => setJump(n => n + 1)} unlisted={unlisted} />
    <div key="stages" className="fc2-four"><Stages keep={place} ctx={ctx} detail={detail} unit={unit} go={go} steps={steps} stage={stage} framing={[]} designItem={undefined} refreshAbove /></div>
    <UnitSections key="unit" keep={place} ctx={ctx} detail={detail} unit={unit} jump={jump} rejection={rejection}>
      <AllRounds key="rounds" unit={unit} place={place} />
      <RetryFindings key="found" unit={unit} place={place} />
    </UnitSections>
  </>
}

function InspectorContent(p: ContentProps & Kept & { clock: CiClock; onRetry: () => void }) {
  const { ctx, detail, route, go } = p
  useServedGates(ctx, detail.workstream, detail.units)
  const unit = detail.units.find(u => u.key === route.unit)
  if (route.unit !== null && unit === undefined) return <NotHere title="That unit is not in this workstream" go={go} up />
  const view = detail.work_view ?? null
  if (view === null) return <LimitedContent {...p} />
  return unit === undefined ? <ViewWorkstream {...p} view={view} /> : <ViewUnit {...p} view={view} unit={unit} />
}

function InspectorBody({ ctx, ws, route, go, place }: InspectorProps) {
  const { status } = useStatusQuery(ctx)
  const { query, paused } = useWorkstreamDetail(ctx, ws)
  const { inbox } = useGlobalInbox(ctx)
  const panel = usePausePanel()
  const statusData = status.data
  // Opening the Inspector kicks the server's Merge Gate / summary refresh (throttled to once per 60 s per workstream).
  useEffect(() => { refreshWorkstream(ctx, statusData, ws) }, [ctx, statusData, ws])
  // While open and visible it asks for the shown Unit's (else every Unit's) due CI refresh: one shared schedule.
  const units = query.data?.units ?? []
  const shown = units.filter(u => u.key === route.unit)
  const clock = useCiClock(ctx, statusData, ws, shown.length > 0 ? shown : units, true)
  const gone = query.data === undefined && query.isError && parseV2Error(query.error).status === 404
  // Said here, above every kind of content, so no branch below can show an older read as the current one.
  const reads: Read[] = [...(query.data === undefined ? [] : [{ id: 'detail', what: 'this Workstream', query }]), { id: 'inbox', what: 'the decisions', query: inbox }]
  return <>
    <ReadNotes key="reads" reads={reads} paused={paused} />
    {route.unit === null ? <DepartedQuestions key="results" ctx={ctx} place="insp" items={inbox.data?.items.filter(i => i.workstream === ws)} /> : null}
    {gone ? <NotHere key="gone" title="That workstream is not here" go={go} /> : <ScreenState key="body" query={heldQuery(query)} onRetry={() => { void query.refetch() }}>
      {detail => <InspectorContent key={`${detail.workstream}\u0000${route.unit ?? ''}`} ctx={ctx} detail={detail} route={route} go={go} clock={clock} place={place} panel={panel}
        settled={!query.isError && !paused && query.isFetching !== true} onRetry={() => { void query.refetch(); void inbox.refetch() }} />}
    </ScreenState>}
  </>
}

interface InspectorProps { ctx: PluginContext; ws: string; route: WsRoute; go: Go; place: Place }

/** The Unit Inspector for `ws`; needs `v2_workstreams` (and posts `POST /v2/refresh` only when `v2_refresh` is served). */
export function Inspector({ ctx, ws, route, go, place }: InspectorProps) {
  const { status } = useStatusQuery(ctx)
  return <div className="fc2-inspector" data-ws={ws}>
    <CapabilityGate key="g" status={status} requires={['v2_workstreams']} surface="The Unit Inspector" onRetry={() => { void status.refetch() }}>
      {() => <InspectorBody key={ws} ctx={ctx} ws={ws} route={route} go={go} place={place} />}
    </CapabilityGate>
  </div>
}

