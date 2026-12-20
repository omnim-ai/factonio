// The Inspector's `Retry assessment` step (Design §6), from the served `retry_limit` only: its stepper glyph and
// caption, its panel (the served label and sentence, then what it reads and changes, its one Card row, the outcomes
// before a result, the served reasoning and fix inventory, and the recorded decision) and its History entry after
// the round it assessed. The read-only explanations are the client's only own copy (§8.9).
import type { ReactNode } from 'react'
import { Disclosure } from '../../components/Disclosure'
import { KeyValue } from '../../components/KeyValue'
import { Spine } from '../../components/Spine'
import { fmtAgo } from '../../pure/formatters'
import type { CardV2, RetryAssessmentV2, RetryDecisionV2, RetryLimitDetailV2, UnitDetailV2 } from '../../types/api.generated'
import { RETRY_NAME, servedRetryDetail } from '../rail/RetryStage'
import { CardRow, CardTime } from './Rounds'

const KNOWN: ReadonlySet<string> = new Set(['verify', 'not_started', 'assessment', 'owner_decision', 'build_allowed', 'amendment', 'stopped'])

/** The Card whose clock a running step shows in its caption: the running assessment, else the running amendment. */
function runningCard(r: RetryLimitDetailV2): CardV2 | null {
  const a = r.assessment?.card ?? null
  if (a !== null && a.status === 'running') return a
  return r.amendment !== null && r.amendment.status === 'running' ? r.amendment : null
}

/** The step's glyph (the shipped one for the served status; an unknown state the neutral ring). */
export const RetryStepGlyph = ({ r }: { r: RetryLimitDetailV2 }) =>
  <Spine states={[KNOWN.has(r.state) ? r.status : 'pending']} labels={[RETRY_NAME]} />

/** The caption: the served label, then ` · <clock>` while its Card runs. */
export function RetryStepSub({ r }: { r: RetryLimitDetailV2 }) {
  const card = runningCard(r)
  if (card === null) return r.label
  return [`${r.label} \u00b7 `, <CardTime key="t" active={card.active_seconds} anchor={card.anchor_epoch_ms} running />]
}

/** A titled group of a stage panel. */
export const Group = ({ title, children }: { title: string; children: ReactNode }) =>
  <div className="fc2-stage-group"><h4 key="h" className="fc2-stage-sub">{title}</h4>{children}</div>

type Phase = 'future' | 'running' | 'done'
const PHASE: Readonly<Record<string, Phase>> = {
  verify: 'future', not_started: 'future', assessment: 'running', owner_decision: 'done', build_allowed: 'done', amendment: 'done', stopped: 'done',
}
const READS: Readonly<Record<Phase, readonly [string, string]>> = { future: ['Will read', 'Will change'], running: ['Reads', 'Changes'], done: ['Read', 'Changed'] }

/** What it reads (the served Change number and the Build briefs: today's count before a result, the briefs up to the
 * served round it ran after once it has one) and that it changes nothing. */
function readRows(unit: UnitDetailV2, phase: Phase, a: RetryAssessmentV2 | null): [string, ReactNode][] {
  const n = unit.change?.change_id
  const change = typeof n === 'number' ? `Change #${n}` : 'the Change'
  const [read, change_] = READS[phase]
  const briefs = phase !== 'done' ? unit.rounds.length : a?.after_round ?? null
  return [[read, `The Specification, ${change} and the ${briefs === null ? '' : `${briefs} `}earlier Build briefs`], [change_, 'Nothing. A Retry assessment is read-only.']]
}

const OUTCOMES: readonly (readonly [string, string])[] = [
  ['One more Build', 'One more Build can fix every remaining violation. The assessment lists each one.'],
  ['A different approach', 'The Specification stands, but this way of building it does not converge.'],
  ['A Specification change', 'What the Specification promises cannot be built as written.'],
  ['A verification fix', 'A scenario, the environment, the Harness or a measurement is wrong, not the Change.'],
]

const Outcomes = () => <Group title="It will recommend one of these">
  <ul className="fc2-ra-outs">{OUTCOMES.map(([name, line]) => <li key={name}><b key="n">{name}</b><span key="t">{line}</span></li>)}</ul>
</Group>

/** The assessment's one Card row: status, title, model, its outcome's served name once known, and the panel's only
 * Card clock. */
export const AssessmentCard = ({ a }: { a: RetryAssessmentV2 }) =>
  <ul className="fc2-cards"><CardRow card={{ ...a.card, verdict: a.outcome_label }} /></ul>

/** The fix inventory as plain text (`#`, `Where`, `Violation`, `Fix`), then one closed `Finding ids` disclosure with
 * each row's ids, numbered like the table. */
function FixInventory({ a, id }: { a: RetryAssessmentV2; id: string }) {
  return <>
    <table key="t" className="fc2-ra-inv">
      <thead><tr><th scope="col" aria-label="Row">{'#'}</th><th scope="col">{'Where'}</th><th scope="col">{'Violation'}</th><th scope="col">{'Fix'}</th></tr></thead>
      <tbody>{a.inventory.map((r, i) => <tr key={String(i)}><td>{String(i + 1)}</td><td>{r.location}</td><td>{r.violation}</td><td>{r.fix}</td></tr>)}</tbody>
    </table>
    {a.text_truncated ? <p key="cut" className="fc2-help" data-part="truncated">{'The list is shortened. The assessment Card holds the full list. '}<code key="c" className="fc2-mono">{a.card.id}</code></p> : null}
    <Disclosure key="ids" id={`${id}-ids`} summary="Finding ids">
      <ol className="fc2-ra-ids">{a.inventory.map((r, i) => <li key={String(i)}><code className="fc2-mono">{r.finding_ids.join(', ')}</code></li>)}</ol>
    </Disclosure>
  </>
}

const ago = (ms: number | null) => (ms === null ? '\u2014' : fmtAgo(new Date(ms).toISOString()))

const Decided = ({ d }: { d: RetryDecisionV2 }) =>
  <Group title="Your decision"><KeyValue rows={[['Choice', d.choice_label], ['Your reason', <span key="w" className="fc2-ra-text">{d.why}</span>], ['Recorded', ago(d.decided_ms)]]} /></Group>

/** After a result: why it concluded, the fix inventory and the recorded decision. */
function Result({ r, a, id }: { r: RetryLimitDetailV2; a: RetryAssessmentV2 | null; id: string }) {
  return <>
    {a?.why ? <Group key="w" title="Why the assessment concluded this"><p className="fc2-ra-text">{a.why}</p></Group> : null}
    {a !== null && a.inventory.length > 0
      ? <Group key="i" title="Fix inventory"><FixInventory a={a} id={id} /></Group>
      : a?.text_truncated ? <p key="cut" className="fc2-help" data-part="truncated">{'Some of the assessment\u2019s text is shortened here.'}</p> : null}
    {r.decision === null ? null : <Decided key="d" d={r.decision} />}
  </>
}

/** The step's panel: the served label and sentence first; an unknown state shows only those. */
export function RetryPanel({ unit }: { unit: UnitDetailV2 }) {
  const r = servedRetryDetail(unit)
  if (r === null) return null
  const phase = Object.hasOwn(PHASE, r.state) ? PHASE[r.state] : undefined
  const a = r.assessment
  return <>
    <p key="lead" className="fc2-ra-lead" data-part="lead"><b key="l">{`${r.label}.`}</b>{` ${r.sentence}`}</p>
    {phase === undefined ? null : <KeyValue key="kv" rows={readRows(unit, phase, a)} />}
    {a === null || phase === undefined ? null : <Group key="card" title="Card"><AssessmentCard a={a} /></Group>}
    {phase === 'future' || phase === 'running' ? <Outcomes key="o" /> : null}
    {phase === 'done' ? <Result key="r" r={r} a={a} id={`fc2-ra-${unit.key.replace(/[^A-Za-z0-9_-]+/g, '-')}`} /> : null}
  </>
}

/** History's entry after the round it assessed (`after_round`; unknown: after the newest), holding its Card row; none
 * before a Card exists. */
export function retryHistory(unit: UnitDetailV2): { after: number | null; node: ReactNode } | null {
  const a = servedRetryDetail(unit)?.assessment ?? null
  if (a === null) return null
  return { after: a.after_round, node: <li key="retry-assessment" className="fc2-round fc2-ra-entry" data-entry="retry-assessment">
    <div key="h" className="fc2-round-head">
      <span key="n" className="fc2-round-name">{RETRY_NAME}</span>
      {a.after_round === null ? null : <span key="r" className="fc2-help">{`after Round ${a.after_round}`}</span>}
    </div>
    <AssessmentCard key="c" a={a} />
  </li> }
}
