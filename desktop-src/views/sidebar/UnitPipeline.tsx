import type { MouseEvent, ReactNode } from 'react'
import { GitIcon, SbIcon } from '../../components/Icons'
import { CK_ICON, CK_SR, CK_WORD, VF_WORD, checkValues, flowAria, gateNodeView, pipelineChecks, retryTitle } from '../../pure/pipeline'
import { checksTone, gateTone, laneMarks, retryChip, splitTone, stageTone } from '../../pure/sidebar'
import type { GitKind, LaneMark, UnitStage } from '../../pure/sidebar'
import type { PanelLane, UnitChecks, UnitFlow } from '../../types/domain'

// A2 Calm Signal Spine (`.fc-vf`): a static 1.5px hairline rail down the left connecting Build (with
// its `↻ n/m` Retry chip), optional Automated Checks [Harness · Formal Check · CI], the parallel
// Code | Behavior split and Merge Gate / Publish PR / Merged. Every stage selects the one detail strip.

/** What the spine reads beyond the flow: per-stage durations, panel lanes and the selection. */
export interface SpineProps {
  flow: UnitFlow
  checks: UnitChecks | null | undefined
  lanes: readonly PanelLane[]
  durations: Readonly<Record<'build' | 'code' | 'behavior', string | null>>
  git: GitKind
  sel: string
  detailId: string
  onSelect: (stage: UnitStage) => void
}

export const BUILD_WORD: Readonly<Record<string, string>> = { done: 'done', running: 'running', attention: 'blocked', needs_input: 'needs reply' }

const pick = (e: MouseEvent, run: () => void) => {
  e?.stopPropagation?.()
  run()
}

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
  const word = BUILD_WORD[flow.impl] || 'queued'
  const dur = p.durations.build
  const content = [
    <span key="l" className="fc-vf-l">{'Build'}</span>,
    dur ? <span key="d" className="fc-vf-meta">{dur}</span> : null,
    r ? null : <span key="w" className="fc-vf-sub">{word}</span>
  ]
  return <div key="build" className="fc-vf-stage" data-node="build" data-state={flow.impl} data-tone={stageTone(flow.impl)}>
    {stageBtn(p, 'build', content, `Build ${word}${dur ? `, ${dur}` : ''}`)}
    {r ? retryButton(p, r) : null}
  </div>
}

function CheckRow({ name, label, check, value }: { name: string; label: string; check: { state: string }; value: string }) {
  return <li className="fc-vf-ck" data-check={name} data-state={check.state}>
    <SbIcon key="i" name={CK_ICON[check.state] || 'dash'} />
    <span key="t" className="t">{label}</span>
    <span key="v" className="v">{value}</span>
    <span key="sr" className="fc-sr">{`: ${CK_SR[check.state] || check.state}`}</span>
  </li>
}

function checksStage(p: SpineProps, c: UnitChecks) {
  const v = checkValues(c)
  const word = c.fastPath ? 'fast-path' : CK_WORD[c.status] || c.status
  const content = [
    <span key="l" className="fc-vf-l">{'Automated Checks'}</span>,
    <span key="w" className="fc-vf-sub fc-vf-ck-word">{c.fastPath ? [<SbIcon key="b" name="bolt" />, word] : word}</span>
  ]
  return <div key="checks" className="fc-vf-stage fc-vf-checks" data-node="checks" data-status={c.status} data-fast={c.fastPath ? 'true' : undefined} data-tone={checksTone(c.status, c.fastPath)}>
    {stageBtn(p, 'checks', content, `Automated Checks ${word}`)}
    <ul key="l" className="fc-vf-ck-list" aria-label="Automated Checks">
      <CheckRow key="h" name="harness" label="Harness" check={c.harness} value={v.harness} />
      <CheckRow key="f" name="formal" label="Formal Check" check={c.formal} value={c.formal.state} />
      <CheckRow key="c" name="ci" label="CI" check={c.ci} value={v.ci} />
    </ul>
  </div>
}

function tileMeta(marks: readonly LaneMark[], word: string, dur: string | null): ReactNode {
  if (!marks.length) return dur ? `${word} · ${dur}` : word
  return marks.map((m, i) => <span key={`m${i}`} className="fc-vf-mark" data-tone={m.tone}>{`${m.vendor} `}<b>{m.mark}</b></span>)
}

function tile(p: SpineProps, stage: 'code' | 'behavior', state: string, phase: string) {
  const name = stage === 'code' ? 'Code' : 'Behavior'
  const word = VF_WORD[state] || state
  const on = p.sel === stage
  return <button key={stage} type="button" className="fc-vf-tile" data-node={stage} data-state={state} data-tone={stageTone(state)} data-action="select-stage" data-stage={stage} aria-pressed={on ? 'true' : 'false'} aria-controls={on ? p.detailId : undefined} aria-label={`${name} Check ${word}`} onClick={(e: MouseEvent) => pick(e, () => p.onSelect(stage))}>
    <span key="h" className="fc-vf-tile-h"><span className="fc-vf-l">{name}</span><span className="fc-vf-dot" aria-hidden="true" /></span>
    <span key="m" className="fc-vf-tile-m">{tileMeta(laneMarks(p.lanes, phase), word, p.durations[stage])}</span>
    {state === 'running' ? <span key="s" className="fc-vf-sweep" aria-hidden="true" /> : null}
  </button>
}

function gateStage(p: SpineProps) {
  const g = gateNodeView(p.flow.gate)
  const tone = gateTone(p.flow.gate)
  const content = [
    <GitIcon key="g" kind={p.git} tone={tone === 'wait' ? 'muted' : tone} />,
    <span key="l" className="fc-vf-l">{g.label}</span>,
    g.sub ? <span key="s" className="fc-vf-sub">{g.sub}</span> : null
  ]
  return <div key="gate" className="fc-vf-stage" data-node="gate" data-state={p.flow.gate.state} data-tone={tone}>
    {stageBtn(p, 'gate', content, g.sub ? `${g.label} ${g.sub}` : g.label)}
  </div>
}

export function UnitPipeline(p: SpineProps) {
  const { ck, held } = pipelineChecks(p.flow, p.checks)
  const r = p.flow.retry
  return <div className="fc-vf" role="group" data-retry={r ? r.state : undefined} data-held={held} aria-label={flowAria(p.flow, ck)}>
    {[
      buildStage(p),
      ck ? checksStage(p, ck) : null,
      <div key="split" className="fc-vf-split" data-tone={splitTone(p.flow.diff, p.flow.bb)}>
        {[tile(p, 'code', p.flow.diff, 'verify-diff'), tile(p, 'behavior', p.flow.bb, 'verify-blackbox')]}
      </div>,
      gateStage(p)
    ]}
  </div>
}
