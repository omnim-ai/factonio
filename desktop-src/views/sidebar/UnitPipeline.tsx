import type { MouseEvent, ReactNode } from 'react'
import { GitIcon, SbIcon } from '../../components/Icons'
import { displayUnitChecks } from '../../pure/checks'
import { checkTimer } from '../../pure/checkTimers'
import type { CheckTimerView } from '../../pure/checkTimers'
import { BUILD_WORD, CK_ICON, CK_SR, VF_WORD, checkValues, checksWord, detailAnchor, flowAria, gateNodeView, isStageRunning, pipelineChecks, retryTitle, wordOf } from '../../pure/pipeline'
import type { DetailAnchor } from '../../pure/pipeline'
import { checksTone, gateTone, laneMarks, retryChip, splitTone, stageTone } from '../../pure/sidebar'
import type { GitKind, LaneMark, UnitStage } from '../../pure/sidebar'
import type { CheckTiming, PanelLane, UnitChecks, UnitFlow } from '../../types/domain'

// A2 Calm Signal Spine (`.fc-vf`): a static 1.5px hairline rail down the left connecting Build (with
// its `↻ n/m` Retry chip), always-visible Automated Checks [Harness · Formal · CI] (`Queued` until a
// run or receipt applies, with live / final timers), the parallel Code |
// Behavior split and Merge Gate / Publish PR / Merged. Every stage selects the one detail popover,
// which opens inline directly beneath that stage while the rail runs on past it.

/** What the spine reads beyond the flow: per-stage durations, panel lanes, the selection and its detail. */
export interface SpineProps {
  flow: UnitFlow
  checks: UnitChecks | null | undefined
  lanes: readonly PanelLane[]
  durations: Readonly<Record<'build' | 'code' | 'behavior', string | null>>
  git: GitKind
  sel: string
  detailId: string
  onSelect: (stage: UnitStage) => void
  detail?: ReactNode
  /** The 1s live-timer clock (ms since epoch). */
  nowMs: number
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
    dur ? <span key="d" className="fc-vf-meta">{dur}</span> : null,
    r ? null : <span key="w" className="fc-vf-sub">{word}</span>
  ]
  return <div key="build" className="fc-vf-stage" data-node="build" data-state={flow.impl} data-tone={stageTone(flow.impl)} data-running={running(run)}>
    {stageBtn(p, 'build', content, `Build ${word}${dur ? `, ${dur}` : ''}`)}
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
    <span key="l" className="fc-vf-l">{'Automated Checks'}</span>,
    t.text ? <span key="d" className="fc-vf-meta">{t.text}</span> : null,
    <span key="w" className="fc-vf-ck-pill" data-tone={tone}>{c.fastPath ? [<SbIcon key="b" name="bolt" />, word] : word}</span>
  ]
  return <div key="checks" className="fc-vf-stage fc-vf-checks" data-node="checks" data-status={c.status} data-fast={c.fastPath ? 'true' : undefined} data-tone={tone} data-running={running(run)} data-slow={slowAttr(t)}>
    {stageBtn(p, 'checks', content, `Automated Checks ${word}${t.text ? `, ${t.text}` : ''}${t.slow ? ', slow' : ''}`)}
    <ul key="g" className="fc-vf-ck-grid" aria-label="Automated Checks">
      <CheckCell key="h" name="harness" label="Harness" check={c.harness} value={v.harness} nowMs={p.nowMs} />
      <CheckCell key="f" name="formal" label="Formal" check={c.formal} value={v.formal} nowMs={p.nowMs} />
      <CheckCell key="c" name="ci" label="CI" check={c.ci} value={v.ci} nowMs={p.nowMs} />
    </ul>
    {sweep(run)}
  </div>
}

function tileMeta(marks: readonly LaneMark[], word: string, dur: string | null): ReactNode {
  if (!marks.length) return dur ? `${word} · ${dur}` : word
  return marks.map((m, i) => <span key={`m${i}`} className="fc-vf-mark" data-tone={m.tone}>{`${m.vendor} `}<b>{m.mark}</b></span>)
}

function tile(p: SpineProps, stage: 'code' | 'behavior', state: string, phase: string) {
  const name = stage === 'code' ? 'Code' : 'Behavior'
  const word = wordOf(VF_WORD, state) ?? state
  const on = p.sel === stage
  const run = isStageRunning(stage, p.flow, p.checks)
  return <button key={stage} type="button" className="fc-vf-tile" data-node={stage} data-state={state} data-tone={stageTone(state)} data-running={running(run)} data-action="select-stage" data-stage={stage} aria-pressed={on ? 'true' : 'false'} aria-controls={on ? p.detailId : undefined} aria-label={`${name} Check ${word}`} onClick={(e: MouseEvent) => pick(e, () => p.onSelect(stage))}>
    <span key="h" className="fc-vf-tile-h"><span className="fc-vf-l">{name}</span><span className="fc-vf-dot" aria-hidden="true" /></span>
    <span key="m" className="fc-vf-tile-m">{tileMeta(laneMarks(p.lanes, phase), word, p.durations[stage])}</span>
    {sweep(run)}
  </button>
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
      <div key="split" className="fc-vf-split" data-tone={splitTone(p.flow.diff, p.flow.bb)}>
        {[tile(p, 'code', p.flow.diff, 'verify-diff'), tile(p, 'behavior', p.flow.bb, 'verify-blackbox')]}
      </div>,
      after('split'),
      gateStage(p),
      after('gate')
    ]}
  </div>
}
