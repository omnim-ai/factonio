import type { ReactElement } from 'react'
import { LoopIcon, SB_ICON, SbIcon } from '../../components/Icons'
import { CK_ICON, CK_SHIELD_MARK, CK_SR, CK_WORD, VF_ICON, VF_WORD, checkValues, flowAria, gateNodeView, pipelineChecks, retryPill, retryTitle } from '../../pure/pipeline'
import type { UnitChecks, UnitFlow } from '../../types/domain'

// Vertical Delivery Unit pipeline (`.fc-vf`): Build → Automated Checks [Harness · Formal Check · CI] →
// Code Check | Behavior Check → Merge Gate / Publish / Merged, with a left-gutter Retry rail. A CSS grid
// capped at 420px; connectors are CSS strokes and triangles, so nothing scales with the pane width.
const vfNodeIcon = (state: string) => (state === 'running' ? <span className="fc-vf-spin" aria-hidden="true" /> : <SbIcon name={VF_ICON[state] || 'check'} />)

function AiNode({ node, label, state }: { node: string; label: string; state: string }) {
  return <div className="fc-vf-node" data-node={node} data-state={state}>
    <span key="l" className="fc-vf-l">{vfNodeIcon(state)}{label}</span>
    <span key="s" className="fc-vf-sub">{VF_WORD[state] || state}</span>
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

function checksHead(c: UnitChecks) {
  const word = c.fastPath ? [<SbIcon key="b" name="bolt" />, 'fast-path'] : CK_WORD[c.status]
  return <div key="h" className="fc-vf-ck-head">
    <svg className="fc-vf-ck-ico" viewBox="0 0 12 12" aria-hidden="true" focusable="false">
      <path key="s" d={SB_ICON.shield} />
      <path key="m" d={CK_SHIELD_MARK[c.fastPath ? 'fast' : c.status]} />
    </svg>
    <span key="k" className="fc-vf-ck-k">{'Automated Checks'}</span>
    <span key="w" className="fc-vf-ck-word">{word}</span>
  </div>
}

function checksWhy(c: UnitChecks) {
  if (!c.lead) return null
  return <p key="y" className="fc-vf-why" role={c.blocked ? 'status' : undefined}>
    <b key="b">{c.lead}</b>
    {c.reason ? ` · ${c.reason}` : null}
  </p>
}

function AutomatedChecks({ checks: c }: { checks: UnitChecks }) {
  const v = checkValues(c)
  return <div className="fc-vf-checks" data-status={c.status} data-fast={c.fastPath ? 'true' : undefined}>
    {checksHead(c)}
    <ul key="l" className="fc-vf-ck-list" aria-label="Automated Checks">
      <CheckRow key="h" name="harness" label="Harness" check={c.harness} value={v.harness} />
      <CheckRow key="f" name="formal" label="Formal Check" check={c.formal} value={c.formal.state} />
      <CheckRow key="c" name="ci" label="CI" check={c.ci} value={v.ci} />
    </ul>
    {checksWhy(c)}
  </div>
}

function retryRail(r: NonNullable<UnitFlow['retry']>): ReactElement[] {
  return [
    <div key="rail" className="fc-vf-rail" data-from={r.from} aria-hidden="true">
      <svg key="s" viewBox="0 0 10 100" preserveAspectRatio="none" focusable="false">
        <path d="M10 0H5Q0 0 0 6V94Q0 100 5 100H10" />
      </svg>
      <span key="h" className="fc-vf-rhead" />
    </div>,
    <span key="pill" className="fc-vf-pill" title={retryTitle(r)}>
      <LoopIcon key="i" />
      {retryPill(r)}
    </span>
  ]
}

const VF_LINK = <div key="link" className="fc-vf-link" aria-hidden="true"><span className="fc-vf-head" /></div>

const VF_FORK = <div key="fork" className="fc-vf-fork" aria-hidden="true">
  <span key="b" className="fc-vf-bar" />
  <span key="h1" className="fc-vf-head" />
  <span key="h2" className="fc-vf-head" />
</div>

const VF_JOIN = <div key="join" className="fc-vf-join" aria-hidden="true">
  <span key="b" className="fc-vf-bar" />
  <span key="h" className="fc-vf-head" />
</div>

function gateNode(flow: UnitFlow) {
  const g = gateNodeView(flow.gate)
  return <div key="gate" className="fc-vf-node" data-node="gate" data-state={flow.gate.state}>
    <span key="l" className="fc-vf-l"><SbIcon key="i" name={g.icon} />{g.label}</span>
    {g.sub ? <span key="s" className="fc-vf-sub">{g.sub}</span> : null}
  </div>
}

export function UnitPipeline({ flow, checks }: { flow: UnitFlow; checks: UnitChecks | null | undefined }) {
  const { ck, held } = pipelineChecks(flow, checks)
  const r = flow.retry
  const children = [
    ...(r ? retryRail(r) : []),
    <div key="build" className="fc-vf-node" data-node="build" data-state={flow.impl}><span className="fc-vf-l">{vfNodeIcon(flow.impl)}{'Build'}</span></div>,
    VF_LINK,
    ck ? <AutomatedChecks key="checks" checks={ck} /> : null,
    VF_FORK,
    <div key="ai" className="fc-vf-ai">
      <AiNode key="code" node="code" label="Code Check" state={flow.diff} />
      <AiNode key="behavior" node="behavior" label="Behavior Check" state={flow.bb} />
    </div>,
    VF_JOIN,
    gateNode(flow)
  ]
  return <div className="fc-vf" role="group" data-retry={r ? r.state : undefined} data-held={held} aria-label={flowAria(flow, ck)}>
    {children}
  </div>
}
