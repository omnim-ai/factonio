import type { MouseEvent, ReactNode } from 'react'
import { CardDuration } from '../../components/CardTimer'
import { GitIcon, SbIcon } from '../../components/Icons'
import type { CardTimerTarget } from '../../pure/cardTimers'
import { displayUnitChecks } from '../../pure/checks'
import { checkTimer } from '../../pure/checkTimers'
import type { CheckTimerView } from '../../pure/checkTimers'
import { fmtDur } from '../../pure/formatters'
import { BUILD_WORD, CK_ICON, CK_SR, VF_ICON, VF_WORD, checkValues, checksWord, detailAnchor, flowAria, gateNodeView, isStageRunning, pipelineChecks, retryTitle, verifyWord, wordOf } from '../../pure/pipeline'
import type { DetailAnchor } from '../../pure/pipeline'
import { checksTone, gateTone, retryChip, splitTone, stageTone, verifyCellMarks } from '../../pure/sidebar'
import type { GitKind, LaneMark, UnitStage } from '../../pure/sidebar'
import type { Card, CheckTiming, PanelLane, UnitChecks, UnitFlow } from '../../types/domain'

// Sidebar Signal Spine (`.fc-vf`): a static 1px hairline rail down the left connecting Build (with
// its `↻ n/m` Retry chip), always-visible Mechanical Verification [Harness · Formal · CI] (`Queued` until a
// run or receipt applies, with live / final timers), the unified AI Verification card [Code | Behavior] and
// Merge Gate / Publish PR / Merged. Every stage selects the one detail popover,
// which opens inline directly beneath that stage while the rail runs on past it.

/** What the spine reads beyond the flow: per-stage durations, panel lanes, the selection and its detail. */
export interface SpineProps {
  flow: UnitFlow
  checks: UnitChecks | null | undefined
  /** Current-round lanes of every active Verification Panel of the unit. */
  lanes: readonly PanelLane[]
  /** Current-round cards: a standard-Rigor Code / Behavior cell's model row reads its newest Verify Card. */
  currentCards?: readonly Card[]
  durations: Readonly<Record<'build' | 'code' | 'behavior', CardTimerTarget | null>>
  git: GitKind
  sel: string
  detailId: string
  onSelect: (stage: UnitStage) => void
  detail?: ReactNode
  /** The 1s live-timer clock (ms since epoch). */
  nowMs: number
  /** The `/cards` snapshot anchor (ms) running-card timers tick from; null freezes them. */
  cardAnchorMs: number | null
}

const pick = (e: MouseEvent, run: () => void) => {
  e?.stopPropagation?.()
  run()
}

const sweep = (on: boolean) => (on ? <span key="sw" className="fc-vf-sweep-wrap" aria-hidden="true"><span className="fc-vf-sweep" /></span> : null)

const running = (on: boolean) => (on ? 'true' : undefined)

const slowAttr = (t: CheckTimerView) => (t.slow ? 'true' : undefined)

function stageBtn(p: SpineProps, stage: UnitStage, content: ReactNode, label: string) {
  const on = p.sel === stage
  return <button key="b" type="button" className="fc-vf-btn" data-action="select-stage" data-stage={stage} aria-pressed={on ? 'true' : 'false'} aria-controls={on ? p.detailId : undefined} aria-label={label} onClick={(e: MouseEvent) => pick(e, () => p.onSelect(stage))}>
    {content}
  </button>
}

function retryButton(p: SpineProps, r: NonNullable<UnitFlow['retry']>) {
  return <button key="r" type="button" className="fc-vf-retry" data-action="select-retry" data-state={r.state} aria-pressed={p.sel === 'history' ? 'true' : 'false'} aria-label={`${retryTitle(r)}. Show round history`} title={retryTitle(r)} onClick={(e: MouseEvent) => pick(e, () => p.onSelect('history'))}>
    {retryChip(r)}
  </button>
}

function buildStage(p: SpineProps) {
  const { flow } = p
  const r = flow.retry
  const word = wordOf(BUILD_WORD, flow.impl) ?? 'Queued'
  const dur = p.durations.build
  const run = isStageRunning('build', flow, p.checks)
  const content = [
    <span key="l" className="fc-vf-l">{'Build'}</span>,
    dur ? <CardDuration key="d" baseSeconds={dur.baseSeconds} running={dur.running} anchorMs={p.cardAnchorMs} className="fc-vf-meta" /> : null,
    r ? null : <span key="w" className="fc-vf-sub">{word}</span>
  ]
  // The label stays on the snapshot duration: screen readers never churn every second.
  return <div key="build" className="fc-vf-stage" data-node="build" data-state={flow.impl} data-tone={stageTone(flow.impl)} data-running={running(run)}>
    {stageBtn(p, 'build', content, `Build ${word}${dur ? `, ${fmtDur(dur.baseSeconds)}` : ''}`)}
    {r ? retryButton(p, r) : null}
    {sweep(run)}
  </div>
}

function CheckCell({ name, label, check, value, nowMs }: { name: string; label: string; check: CheckTiming & { state: string }; value: string; nowMs: number }) {
  const t = checkTimer(check, check.state, nowMs)
  return <li className="fc-vf-ck" data-check={name} data-state={check.state} data-slow={slowAttr(t)}>
    <span key="k" className="fc-vf-ck-k">
      <SbIcon key="i" name={wordOf(CK_ICON, check.state) ?? 'dash'} />
      <span key="t" className="t">{label}</span>
    </span>
    <span key="v" className="v">{value}</span>
    {t.text ? <span key="d" className="fc-vf-ck-dur">{t.text}</span> : null}
    <span key="sr" className="fc-sr">{`: ${wordOf(CK_SR, check.state) ?? check.state}${t.slow ? ', slow' : ''}`}</span>
  </li>
}

function checksStage(p: SpineProps, c: UnitChecks) {
  const v = checkValues(c)
  const word = checksWord(c) || c.status
  const tone = checksTone(c.status, c.fastPath)
  const run = isStageRunning('checks', p.flow, c)
  const t = checkTimer(c, c.status, p.nowMs)
  const content = [
    <span key="l" className="fc-vf-l">{'Mechanical Verification'}</span>,
    t.text ? <span key="d" className="fc-vf-meta">{t.text}</span> : null,
    <span key="w" className="fc-vf-ck-pill" data-tone={tone}>{c.fastPath ? [<SbIcon key="b" name="bolt" />, word] : word}</span>
  ]
  return <div key="checks" className="fc-vf-stage fc-vf-checks" data-node="checks" data-status={c.status} data-fast={c.fastPath ? 'true' : undefined} data-tone={tone} data-running={running(run)} data-slow={slowAttr(t)}>
    {stageBtn(p, 'checks', content, `Mechanical Verification ${word}${t.text ? `, ${t.text}` : ''}${t.slow ? ', slow' : ''}`)}
    <ul key="g" className="fc-vf-ck-grid" aria-label="Mechanical Verification">
      <CheckCell key="h" name="harness" label="Harness" check={c.harness} value={v.harness} nowMs={p.nowMs} />
      <CheckCell key="f" name="formal" label="Formal" check={c.formal} value={v.formal} nowMs={p.nowMs} />
      <CheckCell key="c" name="ci" label="CI" check={c.ci} value={v.ci} nowMs={p.nowMs} />
    </ul>
    {sweep(run)}
  </div>
}

// Lane rows stack vertically, one `<model> <mark> <timer>` per row (full `provider/model` on hover); a running lane's timer ticks in its own leaf.
function laneRow(m: LaneMark, i: number, anchorMs: number | null) {
  return <span key={`m${i}`} className="fc-vf-mark" data-tone={m.tone} data-status={m.status ?? undefined} title={m.title ?? undefined}>
    <span key="v" className="fc-vf-mark-v">{m.label}</span>
    <b key="g" className="fc-vf-mark-g">{m.mark}</b>
    {m.durationSeconds !== null ? <CardDuration key="d" baseSeconds={m.durationSeconds} running={m.status === 'running'} anchorMs={anchorMs} className="fc-vf-cell-dur" /> : null}
  </span>
}

function cellMeta(marks: readonly LaneMark[], word: string, dur: CardTimerTarget | null, anchorMs: number | null): ReactNode {
  if (marks.length) return marks.map((m, i) => laneRow(m, i, anchorMs))
  return [<span key="v" className="v">{word}</span>, dur ? <CardDuration key="d" baseSeconds={dur.baseSeconds} running={dur.running} anchorMs={anchorMs} className="fc-vf-cell-dur" /> : null]
}

function verifyCell(p: SpineProps, stage: 'code' | 'behavior', state: string, phase: string) {
  const name = stage === 'code' ? 'Code' : 'Behavior'
  const word = wordOf(VF_WORD, state) ?? state
  const on = p.sel === stage
  const marks = verifyCellMarks(p.lanes, p.currentCards ?? [], stage, phase, state)
  return <button key={stage} type="button" className="fc-vf-cell" data-node={stage} data-state={state} data-tone={stageTone(state)} data-running={running(isStageRunning(stage, p.flow, p.checks))} data-action="select-stage" data-stage={stage} aria-pressed={on ? 'true' : 'false'} aria-controls={on ? p.detailId : undefined} aria-label={`${name} Check ${word}`} onClick={(e: MouseEvent) => pick(e, () => p.onSelect(stage))}>
    <span key="k" className="fc-vf-cell-k"><SbIcon key="i" name={wordOf(VF_ICON, state) ?? 'ring'} /><span key="t" className="t">{name}</span></span>
    <span key="m" className="fc-vf-cell-m" data-lanes={marks.length ? 'true' : undefined}>{cellMeta(marks, word, p.durations[stage], p.cardAnchorMs)}</span>
  </button>
}

// AI Verification mirrors the Mechanical Verification card: a header + combined pill over a Code | Behavior grid.
function verifyStage(p: SpineProps) {
  const { diff, bb } = p.flow
  const tone = splitTone(diff, bb)
  const run = isStageRunning('verify', p.flow, p.checks)
  return <div key="verify" className="fc-vf-stage fc-vf-verify" data-node="verify" data-tone={tone} data-running={running(run)}>
    <div key="h" className="fc-vf-head">
      <span key="l" className="fc-vf-l">{'AI Verification'}</span>
      <span key="w" className="fc-vf-ck-pill" data-tone={tone}>{verifyWord(diff, bb)}</span>
    </div>
    <div key="g" className="fc-vf-vf-grid" role="group" aria-label="AI Verification">
      {[verifyCell(p, 'code', diff, 'verify-code'), verifyCell(p, 'behavior', bb, 'verify-behavior')]}
    </div>
    {sweep(run)}
  </div>
}

function gateStage(p: SpineProps) {
  const g = gateNodeView(p.flow.gate)
  const tone = gateTone(p.flow.gate)
  const run = isStageRunning('gate', p.flow, p.checks)
  const content = [
    <GitIcon key="g" kind={p.git} tone={tone === 'wait' ? 'muted' : tone} />,
    <span key="l" className="fc-vf-l">{g.label}</span>,
    g.sub ? <span key="s" className="fc-vf-sub">{g.sub}</span> : null
  ]
  return <div key="gate" className="fc-vf-stage" data-node="gate" data-state={p.flow.gate.state} data-tone={tone} data-running={running(run)}>
    {stageBtn(p, 'gate', content, g.sub ? `${g.label} ${g.sub}` : g.label)}
    {sweep(run)}
  </div>
}

export function UnitPipeline(p: SpineProps) {
  const { ck, held } = pipelineChecks(p.flow, p.checks)
  const r = p.flow.retry
  const anchor = p.detail ? detailAnchor(p.sel, true) : null
  const after = (a: DetailAnchor) => (anchor === a ? p.detail : null)
  return <div className="fc-vf" role="group" data-retry={r ? r.state : undefined} data-held={held} aria-label={flowAria(p.flow, ck)}>
    {[
      buildStage(p),
      after('build'),
      checksStage(p, displayUnitChecks(ck)),
      after('checks'),
      verifyStage(p),
      after('split'),
      gateStage(p),
      after('gate')
    ]}
  </div>
}
