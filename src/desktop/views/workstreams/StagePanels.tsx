// The Unit Inspector's stage panels: Define and Design (one per phase), Build, Mechanical Verification, AI
// Verification, a served Retry assessment and Merge Gate, each rendering only served fields.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { actionId } from '../../api/actions'
import { openExternalUrl } from '../../api/host'
import { useRefusals } from '../../api/locks'
import { RETRY_STAGE } from '../../api/routes'
import { host } from '../../api/runtime'
import { ActionControl } from '../../components/ActionControl'
import { Cell, ToneGlyph } from '../../components/Cell'
import { CiNote, LastChecked, STALE_GATE, gateHead, lastOf, useCiView } from '../../components/CiEvidence'
import type { CiShownAt, CiView } from '../../components/CiEvidence'
import { CopyCommand } from '../../components/CopyCommand'
import { KeyValue } from '../../components/KeyValue'
import { GATE_SETTLED, Spine, gateIdle, stageStateWord } from '../../components/Spine'
import { fmtAgo, fmtDur, plural, shortSha } from '../../pure/formatters'
import type { ActionV2, CheckV2, FramingStepV2, InboxItemV2, MergeGateV2, PanelV2, StageV2, UnitDetailV2, WorkstreamDetailResponse } from '../../types/api.generated'
import { framingIdle } from '../rail/FramingRows'
import { Group, RetryPanel } from './RetryPanel'
import { CardRow, RoundList, VendorChip } from './Rounds'

/** Served actions; `emphasis`: the first is the one filled button (the selected needs-you item's); `onDone` receives
 * a successful post's served result and its action. */
export const Actions = ({ ctx, actions, emphasis = false, onDone }: { ctx: PluginContext; actions: readonly ActionV2[]; emphasis?: boolean; onDone?: (result: unknown, action: ActionV2) => void }) =>
  <div className="fc2-acts" data-emphasis={emphasis ? 'primary' : undefined}>{actions.map(a =>
    <ActionControl key={actionId(a)} ctx={ctx} action={a} {...(onDone === undefined ? {} : { onDone: (r: unknown) => onDone(r, a) })} />)}</div>

/** A served decision outcome: its `message` and whether the Workstream's session was asked to continue (`notified`,
 * a strict boolean); null when either is absent or malformed (an older server). */
export const messageOf = (result: unknown): { message: string; notified: boolean } | null => {
  const r = result as { message?: unknown; notified?: unknown } | null
  return r !== null && typeof r === 'object' && typeof r.message === 'string' && typeof r.notified === 'boolean'
    ? { message: r.message, notified: r.notified } : null
}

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

/** `<status> · <duration>` of one served stage. */
export function stageSub(stage: Pick<StageV2, 'status' | 'started_ms' | 'ended_ms'>): string {
  const word = stageStateWord(stage.status)
  return stage.started_ms !== null && stage.ended_ms !== null ? `${word} · ${fmtDur((stage.ended_ms - stage.started_ms) / 1000)}` : word
}

const DESIGN_RESULT = 'design-decision-result'
const DESIGN_CARD = 'design-decision-card'
/** A recorded decision whose response names no delivery (an older server): nothing is implied about the chat. */
export const DESIGN_RECORDED = 'Decision recorded. If the Workstream\u2019s chat does not continue with it, continue there.'

const cardOf = (a: ActionV2): string => String(a.pins['card_id'] ?? '')

/** The kept outcome of the last Design decision recorded here on `ws` (shown while no other Design Card is offered)
 * and the `onDone` that keeps one: the served message, else `DESIGN_RECORDED`; no session asked to continue also
 * raises a warning. */
function useDesignOutcome(ctx: PluginContext, ws: string, acts: readonly ActionV2[]) {
  const results = useRefusals(ctx, DESIGN_RESULT)
  const cards = useRefusals(ctx, DESIGN_CARD)
  const said = acts.every(a => cardOf(a) === cards.get(ws)) ? results.get(ws) : null
  const onDone = (result: unknown, action: ActionV2) => {
    const out = messageOf(result)
    cards.set(ws, cardOf(action))
    results.set(ws, out?.message ?? DESIGN_RECORDED)
    if (out?.notified === false) host.notify({ kind: 'warning', message: out.message })
  }
  return { said, onDone }
}

const designActs = (actions: readonly ActionV2[], item: InboxItemV2 | undefined): readonly ActionV2[] =>
  actions.length > 0 ? actions : item?.actions ?? []

/** The design decision: the workstream's served actions (else its item's); while its item needs you, its sentence and
 * the filled first action; a recorded decision's served message, as text, stays after the actions and item clear. */
function DesignDecision({ ctx, ws, actions, item }: { ctx: PluginContext; ws: string; actions: readonly ActionV2[]; item: InboxItemV2 | undefined }) {
  const needs = item?.needs_you === true
  const acts = designActs(actions, item)
  const { said, onDone } = useDesignOutcome(ctx, ws, acts)
  if (!needs && acts.length === 0 && said === null) return null
  return <div className="fc2-stage-group" data-lane={needs ? 'needs_you' : undefined}>
    {needs ? <p key="s">{item.sentence}</p> : null}
    {acts.length > 0 ? <Actions key="a" ctx={ctx} actions={acts} emphasis={needs} onDone={onDone} /> : null}
    {said === null ? null : <p key="r" className="fc2-help" role="status" data-part="design-outcome">{said}</p>}
  </div>
}

export interface FramingPanelProps { ctx: PluginContext; detail: WorkstreamDetailResponse; step: FramingStepV2; item: InboxItemV2 | undefined }

/** A Define or Design panel: `Mode` (Define), its served cards and Arenas (else the idle line), and on Design its decision. */
function FramingPanel({ ctx, detail, step, item }: FramingPanelProps) {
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
    {step.phase === 'design' ? <DesignDecision key="d" ctx={ctx} ws={detail.workstream} actions={detail.actions} item={item} /> : null}
  </>
}

function BuildPanel({ unit }: { unit: UnitDetailV2 }) {
  const isBuild = (c: { phase: string | null }) => c.phase === 'build'
  const rounds = unit.rounds.filter(r => r.cards.some(isBuild))
  return rounds.length > 0 ? <RoundList rounds={rounds} keep={isBuild} /> : <NotStarted>{'Not started. Build begins when the unit is planned.'}</NotStarted>
}

/** One check row; a CI row of historical evidence (`last`) keeps its word as `Last: …` beside a static ring. */
function CheckRow({ ctx, check, last }: { ctx: PluginContext; check: CheckV2; last: CiView | null }) {
  const old = check.group === 'ci' && last?.historical === true
  return <li className="fc2-check" data-state={old ? 'pending' : check.state} data-name={check.name}>
    <Spine key="g" states={[old ? 'pending' : check.state]} labels={[check.name]} />
    <span key="n" className="fc2-check-name">
      <span key="g" className="fc2-help">{check.group}</span>
      <code key="c" className="fc2-mono">{check.name}</code>
      {old ? <span key="l" className="fc2-ci-last">{lastOf(last, capitalized(stageStateWord(check.state)))}</span> : null}
    </span>
    {check.url ? <button key="u" type="button" className="fc2-link" data-action="open-run" onClick={() => openExternalUrl(ctx, check.url ?? '')}>{'Open the run'}</button> : null}
    {check.repro_command ? <CopyCommand key="r" ctx={ctx} command={check.repro_command} what="repro command" /> : null}
  </li>
}

const capitalized = (word: string) => `${word.charAt(0).toUpperCase()}${word.slice(1)}`

function MechanicalPanel({ ctx, unit, ci }: { ctx: PluginContext; unit: UnitDetailV2; ci: CiShownAt }) {
  if (unit.checks.length === 0) return <NotStarted>{'Not started. It runs the approved harness commands and the Formal Check when Build finishes.'}</NotStarted>
  return <ul className="fc2-checks">{unit.checks.map(c => <CheckRow key={`${c.group}/${c.name}`} ctx={ctx} check={c} last={ci.view} />)}</ul>
}

function PanelLanes({ panel }: { panel: PanelV2 }) {
  const rows: [string, ReactNode][] = [['Consensus', panel.consensus]]
  if (panel.has_disagreement) rows.push(['Dissent', panel.dissent_lead ?? 'A lane disagrees.'])
  return <>
    <KeyValue key="kv" rows={rows} />
    <ul key="l" className="fc2-cards" aria-label="Verification Panel lanes">
      {panel.lanes.map(l => <li key={l.card_id} className="fc2-card" data-id={l.card_id} data-status={l.status}>
        <span key="p" className="fc2-card-status">{l.phase ?? l.status}</span>
        <VendorChip key="v" vendor={l.vendor} model={l.model_short} />
        <span key="vd" className="fc2-card-title">{l.verdict ?? l.status}</span>
      </li>)}
    </ul>
  </>
}

function AiPanel({ ctx, unit }: { ctx: PluginContext; unit: UnitDetailV2 }) {
  const isVerify = (c: { phase: string | null }) => c.phase !== null && c.phase !== 'build'
  const rounds = unit.rounds.filter(r => r.cards.some(isVerify))
  const body = unit.panel !== null
    ? <PanelLanes key="p" panel={unit.panel} />
    : rounds.length > 0 ? <RoundList key="r" rounds={rounds} keep={isVerify} /> : <NotStarted key="n">{'Not started. Code Check and Behavior Check run after Mechanical Verification.'}</NotStarted>
  return <>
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
  const rows: [string, ReactNode][] = [['State', old ? 'Unconfirmed' : stageStateWord(gate.state)], ['Method', gate.method ?? '—']]
  const head = gateHead(gate, ci)
  rows.push([old ? 'Observed head' : 'Head', head ? <code key="sha" className="fc2-mono">{shortSha(head)}</code> : '—'])
  if (ci === null) rows.push(['Checked', msAgo(gate.snapshot_ms)])
  return <KeyValue rows={rows} />
}

function GatePanel({ ctx, unit, ci }: { ctx: PluginContext; unit: UnitDetailV2; ci: CiShownAt }) {
  const gate = unit.merge_gate
  const v = ci.view
  const acts = <StageActions key="acts" ctx={ctx} unit={unit} stage="merge_gate" />
  const lead = [<CiNote key="ci" view={v} />, <LastChecked key="t" view={v} nowMs={ci.nowMs} />]
  if (gate === null) return <>{acts}{lead}<NotStarted key="n">{gateIdle(unit)}</NotStarted></>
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

export interface PanelProps { ctx: PluginContext; detail: WorkstreamDetailResponse; unit: UnitDetailV2 | null }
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
