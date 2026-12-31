// The Unit Inspector's stage panels: Define and Design (one per phase), Build, Mechanical Verification, AI
// Verification, a served Retry assessment and Merge Gate, each rendering only served fields.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { questionId } from '../directives/DecisionCard'
import { actionId, useActionExecutor } from '../../api/actions'
import { openExternalUrl } from '../../api/host'
import { RETRY_STAGE } from '../../api/routes'
import { ActionControl } from '../../components/ActionControl'
import { Cell, ToneGlyph } from '../../components/Cell'
import { CiNote, LastChecked, STALE_GATE, gateHead, lastOf, useCiView } from '../../components/CiEvidence'
import type { CiShownAt, CiView } from '../../components/CiEvidence'
import { CopyCommand } from '../../components/CopyCommand'
import { KeyValue } from '../../components/KeyValue'
import { CrashStop, PastRun } from '../../components/RunHistory'
import { GATE_SETTLED, Spine, StateGlyph, UNCONFIRMED, capitalized, displayView, framingStepView, gateIdle, stageIdle, stageStateWord } from '../../components/Spine'
import type { StageHint } from '../../components/Spine'
import { fmtAgo, fmtDur, plural, shortSha } from '../../pure/formatters'
import type { ActionV2, CardV2, CheckV2, FramingStepV2, InboxItemV2, MechanicalRunV2, MergeGateV2, PanelV2, StageV2, UnitDetailV2, WorkstreamDetailResponse } from '../../types/api.generated'
import { StepTime, framingIdle } from '../rail/FramingRows'
import { harnessRunState, keyedChecks } from '../rail/StageRows'
import { phaseName } from '../rail/SpineLanes'
import { useTaxonomy } from './data'
import { Group, RetryPanel } from './RetryPanel'
import { CardRow, PastRow, RoundList, ServedState, VendorChip } from './Rounds'
import type { Keep } from '../../components/Disclosure'

/** Served actions; `emphasis`: the first is the one filled button (the selected needs-you item's). */
export const Actions = ({ ctx, actions, topic, emphasis = false }: { ctx: PluginContext; actions: readonly ActionV2[]; topic?: string; emphasis?: boolean }) =>
  <div className="fc2-acts" data-emphasis={emphasis ? 'primary' : undefined}>{actions.map(a => <ActionControl key={actionId(a)} ctx={ctx} action={a} topic={topic} />)}</div>

/** Served unit action kinds that render in their stage panel (not in the owner bar), by stage. */
const STAGE_ACTIONS: Readonly<Record<string, string>> = { recheck_panel: 'ai_verification', refresh_gate: 'merge_gate' }
export const STAGE_ACTION_KINDS: readonly string[] = Object.keys(STAGE_ACTIONS)

/** The unit's served actions that belong to `stage` (`Re-check panel`, `Refresh gate`); nothing when none is served. */
function StageActions({ ctx, unit, stage }: { ctx: PluginContext; unit: UnitDetailV2; stage: string }) {
  const actions = unit.actions.filter(a => Object.hasOwn(STAGE_ACTIONS, a.kind) && STAGE_ACTIONS[a.kind] === stage)
  return actions.length > 0 ? <Actions ctx={ctx} actions={actions} /> : null
}

const NotStarted = ({ children }: { children: string }) => <p className="fc2-help" data-empty="stage">{children}</p>

const msAgo = (ms: number | null): string => (ms === null ? '—' : fmtAgo(new Date(ms).toISOString()))

/** `<status> · <duration>` of one served stage; `own`: the Merge Gate's own word for its status. */
export function stageSub(stage: Pick<StageV2, 'status' | 'started_ms' | 'ended_ms'>, hint: StageHint, own: string | null = null): string {
  const word = own?.toLowerCase() ?? stageStateWord(stage.status, hint)
  return stage.started_ms !== null && stage.ended_ms !== null ? `${word} · ${fmtDur((stage.ended_ms - stage.started_ms) / 1000)}` : word
}

/** The Inbox group shown in this step, not the option the owner picked. */
export const DESIGN_TOPIC = 'approve_design'

/** A worker's own reply controls stay on its card. They must not mask a separate question here. */
function designActions({ detail, item, step }: FramingPanelProps) {
  if (!item && step.status !== 'awaiting') return []
  const worker = item?.kind === 'reply_blocked' ? questionId(item) : null
  const separate = (a: { kind: string; pins: Record<string, unknown> }) => a.kind === 'decide' && a.pins['question'] !== worker
  const own = item?.actions.filter(separate) ?? []
  return own.length > 0 ? own : detail.actions.filter(separate)
}

/** A new Design waiting for approval replaces the previous receipt, even when listed above. */
export function useDesignReceipt(ctx: PluginContext, stream: string, step: FramingStepV2 | undefined) {
  const receipt = useActionExecutor(ctx).questionReceipt(stream, DESIGN_TOPIC)
  return step?.phase === 'design' && step.status !== 'awaiting' ? receipt : undefined
}

function DesignDecision(props: FramingPanelProps) {
  const { ctx, detail, item, step } = props
  const needs = item?.needs_you === true
  const acts = designActions(props)
  const receipt = useDesignReceipt(ctx, detail.workstream, step)
  if (!needs && acts.length === 0 && !receipt) return null
  return <div className="fc2-stage-group" data-lane={needs ? 'needs_you' : undefined}>
    {needs ? <p key="s">{item.sentence}</p> : null}
    {acts.length > 0 ? <Actions key="a" ctx={ctx} topic={DESIGN_TOPIC} actions={acts} emphasis={needs} />
      : receipt ? <p key="r" className="fc2-help" role="status">{receipt}</p> : null}
  </div>
}

/** `<word>` or `<word> · <time>`; a running step's time ticks. */
export function FramingSub({ step }: { step: FramingStepV2 }) {
  const word = framingStepView(step.status).word
  const timed = (step.status === 'running' && step.latest !== null) || step.wall_seconds !== null
  return timed ? [`${word} · `, <StepTime key="t" step={step} />] : word
}

export interface FramingPanelProps { ctx: PluginContext; detail: WorkstreamDetailResponse; step: FramingStepV2; item: InboxItemV2 | undefined }

/** A Define or Design panel: `Mode` (Define), its served cards and Arenas (else the idle line), and on Design its decision. */
export function FramingPanel({ ctx, detail, step, item }: FramingPanelProps) {
  const cards = (detail.framing_cards ?? []).filter(c => c.phase === step.phase)
  const arenas = (detail.arenas ?? []).filter(a => a.target === step.phase)
  const idle = framingIdle(step)
  return <>
    {step.phase === 'define' && detail.mode ? <p key="m" className="fc2-facts"><span>{`Mode: ${detail.mode}`}</span></p> : null}
    {cards.length > 0
      ? <Group key="c" title="Cards"><ul className="fc2-cards">{cards.map(c => <CardRow key={c.id} card={c} />)}</ul></Group>
      : idle === null ? null : <NotStarted key="i">{idle}</NotStarted>}
    {arenas.length > 0 ? <Group key="a" title="Arenas"><ul className="fc2-cards" aria-label="Arenas">
      {arenas.map(a => <li key={a.arena_id} className="fc2-card" data-arena={a.arena_id} data-status={a.status}>
        <span key="s" className="fc2-card-status">{a.status}</span>
        <span key="t" className="fc2-card-title">{a.title ?? a.arena_id}</span>
        <span key="n" className="fc2-help">{plural(a.candidate_count, 'candidate', 'candidates')}</span>
      </li>)}
    </ul></Group> : null}
    {step.phase === 'design' ? <DesignDecision key="d" ctx={ctx} detail={detail} step={step} item={item} /> : null}
  </>
}

/** The newest round's current Cards the dispatcher stopped after crashes: what they wait on, and why. */
function Stops({ unit, keep, work }: { unit: UnitDetailV2; keep: (c: CardV2) => boolean; work: (c: CardV2) => string }) {
  return (unit.rounds.at(-1)?.cards ?? []).filter(c => keep(c) && c.crash_stop != null && !c.superseded)
    .map(c => {
      const view = displayView(c.display_status ?? 'blocked')
      return <p key={`stop/${c.id}`} className="fc2-note" data-tone={view?.tone ?? 'bad'}><b key="b">{capitalized(view?.word ?? 'blocked')}</b>{' '}<CrashStop key="s" stop={c.crash_stop} work={work(c)} /></p>
    })
}

function BuildPanel({ unit }: { unit: UnitDetailV2 }) {
  const isBuild = (c: CardV2) => c.phase === 'build'
  const rounds = unit.rounds.filter(r => r.cards.some(isBuild))
  return rounds.length > 0 ? [<Stops key="s" unit={unit} keep={isBuild} work={() => 'Build'} />, <RoundList key="r" rounds={rounds} keep={isBuild} />] : <NotStarted>{stageIdle(unit, 'build')}</NotStarted>
}

/** One check row; a CI row of historical evidence (`last`) keeps its word as `Last: …` beside a static ring. */
function CheckRow({ ctx, check, last }: { ctx: PluginContext; check: CheckV2; last: CiView | null }) {
  const old = check.group === 'ci' && last?.historical === true
  return <li className="fc2-check" data-state={old ? 'pending' : check.state} data-name={check.name}>
    <Spine key="g" states={[old ? 'pending' : check.state]} hints={[old ? UNCONFIRMED : 'waiting']} labels={[check.name]} />
    <span key="n" className="fc2-check-name">
      <span key="g" className="fc2-help">{check.group}</span>
      <code key="c" className="fc2-mono">{check.name}</code>
      {old ? <span key="l" className="fc2-ci-last">{lastOf(last, capitalized(stageStateWord(check.state, 'waiting')))}</span> : null}
    </span>
    {check.url ? <button key="u" type="button" className="fc2-link" data-action="open-run" onClick={() => openExternalUrl(ctx, check.url ?? '')}>{'Open the run'}</button> : null}
    {check.repro_command ? <CopyCommand key="r" ctx={ctx} command={check.repro_command} what="repro command" /> : null}
  </li>
}

const receiptWords = (m: MechanicalRunV2) => [`Harness ${m.harness_passed}/${m.harness_total}`, ...(m.formal === null ? [] : [`Formal ${stageStateWord(m.formal)}`])].join(' \u00b7 ')

/** Each round that replaced a receipt: every receipt of it, oldest first, the governing one last. */
function Receipts({ unit }: { unit: UnitDetailV2 }) {
  const rounds = unit.rounds.flatMap(r => (r.mechanical != null && r.mechanical.earlier_runs.length > 0 ? [{ index: r.index, all: [...r.mechanical.earlier_runs, r.mechanical] }] : []))
  return rounds.map(r => <Group key={`r${r.index}`} title={`Round ${r.index}`}>
    <ol className="fc2-pasts" aria-label={`Mechanical Verification runs of round ${r.index}, oldest first`}>
      {r.all.map((m, i) => <PastRun key={String(i)} glyph={<StateGlyph state={harnessRunState(m)} />} secs={m.duration_seconds}>{receiptWords(m)}</PastRun>)}
    </ol>
  </Group>)
}

function MechanicalPanel({ ctx, unit, ci }: { ctx: PluginContext; unit: UnitDetailV2; ci: CiShownAt }) {
  const past = <Receipts key="p" unit={unit} />
  if (unit.checks.length === 0) return <>{past}<NotStarted key="n">{stageIdle(unit, 'mechanical_verification')}</NotStarted></>
  return <>{past}<ul key="c" className="fc2-checks">{keyedChecks(unit.checks).map(([key, c]) => <CheckRow key={key} ctx={ctx} check={c} last={ci.view} />)}</ul></>
}

function PanelLanes({ panel, cards }: { panel: PanelV2; cards: ReadonlyMap<string, CardV2> }) {
  const rows: [string, ReactNode][] = [['Consensus', panel.consensus]]
  if (panel.has_disagreement) rows.push(['Dissent', panel.dissent_lead ?? 'A lane disagrees.'])
  return <>
    <KeyValue key="kv" rows={rows} />
    <ul key="l" className="fc2-cards" aria-label="Verification Panel lanes">
      {panel.lanes.map(l => [<PastRow key={`${l.card_id}/past`} card={cards.get(l.card_id)} />, <li key={l.card_id} className="fc2-card" data-id={l.card_id} data-status={l.status}>
        <span key="p" className="fc2-card-status">{l.phase ?? l.status}</span>
        <VendorChip key="v" vendor={l.vendor} model={l.model_short} />
        <ServedState key="vd" className="fc2-card-title" code={l.display_status} fallback={l.verdict ?? l.status} />
      </li>])}
    </ul>
  </>
}

function AiPanel({ ctx, unit }: { ctx: PluginContext; unit: UnitDetailV2 }) {
  const isVerify = (c: CardV2) => c.phase !== null && c.phase !== 'build'
  const taxonomy = useTaxonomy(ctx) ?? null
  const rounds = unit.rounds.filter(r => r.cards.some(isVerify))
  const body = unit.panel !== null
    ? <PanelLanes key="p" panel={unit.panel} cards={new Map(unit.rounds.flatMap(r => r.cards).map(c => [c.id, c]))} />
    : rounds.length > 0 ? <RoundList key="r" rounds={rounds} keep={isVerify} /> : <NotStarted key="n">{stageIdle(unit, 'ai_verification')}</NotStarted>
  return <>
    <Stops key="st" unit={unit} keep={isVerify} work={c => phaseName(taxonomy, c.phase ?? '')} />
    {body}
    {unit.countersign
      ? <p key="cs" className="fc2-note" data-countersign={unit.countersign.id}>{`Countersigned by the owner · record ${unit.countersign.id}${unit.countersign.panel_id ? ` · panel ${unit.countersign.panel_id}` : ''}`}</p>
      : null}
    <StageActions key="acts" ctx={ctx} unit={unit} stage="ai_verification" />
  </>
}

/** State, Method and Head (of historical evidence: `Unconfirmed` and the `Observed head`); `Checked` only without
 * served freshness (else `Last checked` above). */
function GateFacts({ gate, ci }: { gate: MergeGateV2; ci: CiView | null }) {
  const old = ci?.historical === true
  const rows: [string, ReactNode][] = [['State', old ? 'Unconfirmed' : stageStateWord(gate.state, 'waiting')], ['Method', gate.method ?? '—']]
  const head = gateHead(gate, ci)
  rows.push([old ? 'Observed head' : 'Head', head ? <code key="sha" className="fc2-mono">{shortSha(head)}</code> : '—'])
  if (ci === null) rows.push(['Checked', msAgo(gate.snapshot_ms)])
  return <KeyValue rows={rows} />
}

function GatePanel({ ctx, unit, ci, refreshAbove = false }: { ctx: PluginContext; unit: UnitDetailV2; ci: CiShownAt; refreshAbove?: boolean }) {
  const taxonomy = useTaxonomy(ctx)
  const gate = unit.merge_gate
  const v = ci.view
  const acts = refreshAbove ? null : <StageActions key="acts" ctx={ctx} unit={unit} stage="merge_gate" />
  const lead = [<CiNote key="ci" view={v} />, <LastChecked key="t" view={v} nowMs={ci.nowMs} />]
  if (gate === null) return <>{acts}{lead}<NotStarted key="n">{gateIdle(unit, taxonomy)}</NotStarted></>
  return <>
    {acts}
    {v === null && gate.stale ? <p key="stale" className="fc2-note" data-tone="warn" role="status">{STALE_GATE}</p> : null}
    {lead}
    <GateFacts key="f" gate={gate} ci={v} />
    {unit.state === 'merged' && gate.cells.length === 0 ? <NotStarted key="m">{GATE_SETTLED}</NotStarted> : null}
    <div key="cells" className="fc2-cells">{gate.cells.map(c => (v?.historical === true
      ? <Cell key={c.key} glyph={null} label={c.label} value={c.value ? lastOf(v, c.value) : null} tone="muted" />
      : <Cell key={c.key} glyph={<ToneGlyph tone={c.state} />} label={c.label} value={c.value} />))}</div>
  </>
}

export interface PanelProps { ctx: PluginContext; detail: WorkstreamDetailResponse; unit: UnitDetailV2 | null; refreshAbove?: boolean; keep: Keep }
type UnitPanelProps = PanelProps & { unit: UnitDetailV2; ci: CiShownAt }

const PANELS: Readonly<Record<string, (p: UnitPanelProps) => ReactNode>> = {
  build: BuildPanel,
  mechanical_verification: MechanicalPanel,
  ai_verification: AiPanel,
  merge_gate: GatePanel,
  [RETRY_STAGE]: RetryPanel,
}

/** A unit stage panel, with the unit's CI evidence at its Workstream's clock (watching only: the Inspector asks). */
function UnitPanel({ Panel, ...p }: PanelProps & { unit: UnitDetailV2; Panel: (p: UnitPanelProps) => ReactNode }) {
  const ci = useCiView(p.ctx, p.detail.workstream, p.unit, false)
  return <Panel {...p} ci={ci} />
}

type StagePanelProps = PanelProps & { stage: string; title: string; framing: readonly FramingStepV2[]; designItem: InboxItemV2 | undefined }

/** The selected step's panel (`role="tabpanel"` of the stepper): a Define / Design step, else a unit stage. */
export function StagePanel({ stage, title, framing, designItem, ...p }: StagePanelProps) {
  const step = framing.find(s => s.phase === stage)
  const Panel = p.unit === null || !Object.hasOwn(PANELS, stage) ? undefined : PANELS[stage]
  return <section className="fc2-stage-panel" id="fc2-stage-panel" role="tabpanel" aria-labelledby={`fc2-step-${stage}`} data-stage={stage}>
    <h3 key="h" className="fc2-stage-title">{title}</h3>
    {step !== undefined ? <FramingPanel key="b" ctx={p.ctx} detail={p.detail} step={step} item={designItem} />
      : Panel !== undefined && p.unit !== null ? <UnitPanel key="b" {...p} unit={p.unit} Panel={Panel} /> : null}
  </section>
}
