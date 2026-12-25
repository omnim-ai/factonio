// The Unit's optional `Retry assessment` step on the rail, from the served `retry_limit` only (Design §§2-3): its mark
// and word tone per served state, the closed Unit's one head line, the stage row's live strip (a running amendment
// Card, then the served sentence) and its opened detail. No decision control: the owner decides in the dashboard.
// A backend without the field, or a malformed one, draws nothing.
import type { ReactNode } from 'react'
import { RETRY_KIND } from '../../api/routes'
import { Glyph } from '../../components/Glyph'
import type { GlyphKind } from '../../components/Glyph'
import { fmtAgo, fmtDur } from '../../pure/formatters'
import type { CardV2, RetryAssessmentV2, RetryLimitDetailV2, RetryLimitV2, UnitDetailV2, UnitSummaryV2 } from '../../types/api.generated'
import { LaneRow, cardLane } from './SpineLanes'
import type { Tax } from './SpineLanes'
import { Rows } from './StageRows'

export const RETRY_NAME = 'Retry assessment'

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)
const str = (v: unknown): v is string => typeof v === 'string'

/** The served step when well formed (four served strings); `null` when absent, null or malformed. */
export function servedRetry(unit: UnitSummaryV2): RetryLimitV2 | null {
  const r: unknown = (unit as { retry_limit?: unknown }).retry_limit
  if (!isObj(r) || !str(r['state']) || !str(r['status']) || !str(r['label']) || !str(r['sentence'])) return null
  return { state: r['state'], status: r['status'], label: r['label'], sentence: r['sentence'], featured: r['featured'] === true } as RetryLimitV2
}

const assessmentOf = (a: unknown): RetryAssessmentV2 | null => {
  if (!isObj(a) || !isObj(a['card'])) return null
  return { ...a, inventory: Array.isArray(a['inventory']) ? a['inventory'] : [] } as unknown as RetryAssessmentV2
}

/** The served detail step (its `assessment`, `decision` and `amendment` as served, else null). */
export function servedRetryDetail(unit: UnitDetailV2): RetryLimitDetailV2 | null {
  const base = servedRetry(unit)
  if (base === null) return null
  const r = (unit as { retry_limit?: unknown }).retry_limit as Record<string, unknown>
  const decision = isObj(r['decision']) && str(r['decision']['why']) ? r['decision'] as unknown as RetryLimitDetailV2['decision'] : null
  const amendment = isObj(r['amendment']) ? r['amendment'] as unknown as CardV2 : null
  return { ...base, assessment: assessmentOf(r['assessment']), decision, amendment }
}

/** How a state reads: its mark (shape and tone) and its word tone (`idle` quiet, `live` running, `warn` amber,
 * `fail` red, `said`
 * a recorded decision: primary text, never a status colour). */
export interface RetryView { readonly glyph: GlyphKind; readonly glyphTone: string; readonly tone: 'idle' | 'live' | 'warn' | 'fail' | 'said' }

const QUIET: RetryView = { glyph: 'ring', glyphTone: 'muted', tone: 'idle' }
const ASKS: RetryView = { glyph: 'dia', glyphTone: 'warn', tone: 'warn' }
const STOPPED: RetryView = { glyph: 'x', glyphTone: 'bad', tone: 'fail' }
const BY_STATE: Readonly<Record<string, RetryView>> = {
  verify: QUIET, not_started: QUIET,
  owner_decision: ASKS,
  build_allowed: { glyph: 'check', glyphTone: 'ok', tone: 'said' },
  stopped: { glyph: 'dash', glyphTone: 'muted', tone: 'said' },
}
/** The states a Card decides, by served status (`warn`: an older backend's blocked assessment). */
const BY_CARD: Readonly<Record<string, Readonly<Record<string, RetryView>>>> = {
  assessment: { pending: { glyph: 'clock', glyphTone: 'muted', tone: 'idle' }, running: { glyph: 'running', glyphTone: 'info', tone: 'live' }, needs_input: ASKS, warn: ASKS, fail: STOPPED },
  amendment: { pending: { glyph: 'clock', glyphTone: 'muted', tone: 'said' }, needs_input: ASKS, fail: STOPPED },
}

/** A served state's view: an assessment or amendment by its served status; an unknown state or status from a newer
 * server draws the neutral ring. */
export function retryView(r: Pick<RetryLimitV2, 'state' | 'status'>): RetryView {
  const views = Object.hasOwn(BY_CARD, r.state) ? BY_CARD[r.state] : undefined
  const [from, code] = views === undefined ? [BY_STATE, r.state] : [views, r.status]
  return Object.hasOwn(from, code) ? from[code] ?? QUIET : QUIET
}

/** The step's mark, named `Retry assessment <label>` (decorative when `label` is null). */
export function RetryMark({ r, label }: { r: RetryLimitV2; label: string | null }) {
  const v = retryView(r)
  return <span className="fc2-spine-step" data-tone={v.glyphTone} data-state={r.state}><Glyph kind={v.glyph} label={label} /></span>
}

/** A closed Unit's one 18 px head line under its retry line: mark, name and the served label, cut with an ellipsis
 * when the pane is too narrow (its text and title stay in full). */
export function RetryHeadLine({ unit }: { unit: UnitSummaryV2 }) {
  const r = servedRetry(unit)
  if (r === null) return null
  return <p className="fc2-rl" data-part="retry-limit" data-state={r.state} data-tone={retryView(r).tone} title={`${RETRY_NAME} \u00b7 ${r.label}`}>
    <RetryMark key="g" r={r} label={null} />
    <span key="t" className="fc2-rl-l"><b key="n">{RETRY_NAME}</b>{' \u00b7 '}<span key="w" className="fc2-rl-w">{r.label}</span></span>
  </p>
}

/** The amendment Card in the four-column lane grammar. */
const Amendment = ({ card, taxonomy }: { card: CardV2; taxonomy: Tax }) =>
  <Rows label="Amendment"><LaneRow lane={cardLane(card)} taxonomy={taxonomy} check={false} name="Amendment" /></Rows>

const Sentence = ({ r }: { r: RetryLimitV2 }) => <p className="fc2-rl-say" data-part="retry-sentence">{r.sentence}</p>

interface StepProps { unit: UnitDetailV2; retry: RetryLimitDetailV2; taxonomy: Tax }

const SHOWN: ReadonlySet<unknown> = new Set(['needs_input', 'blocked'])

/** Under the closed row: the amendment Card while it runs or is stopped, then the served sentence. */
export function RetryLive({ retry, taxonomy }: Omit<StepProps, 'unit'>) {
  const a = retry.amendment
  return [a !== null && (a.status === 'running' || SHOWN.has(a.display_status)) ? <Amendment key="a" card={a} taxonomy={taxonomy} /> : null, <Sentence key="s" r={retry} />]
}

const FOUR = 'one more Build, a different approach, a Specification change or a verification fix'
const READ_ONLY = 'it changes no code, Card or decision.'
const CHOICES = 'One more Build, a different approach, a Specification change or a verification fix. You decide in the dashboard.'
const count = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0

/** The fixed explanation of a step with no result yet (Design §8.9); its numbers are served. */
function explanation(unit: UnitDetailV2, r: RetryLimitV2): string | null {
  if (r.state === 'assessment') return `Read-only: ${READ_ONLY} It reads the Specification, the Change and the ${unit.rounds.length} earlier Build briefs, then recommends one of four next steps: ${FOUR}.`
  if (r.state === 'not_started') return `When it runs it is read-only: ${READ_ONLY} It recommends one of four next steps: ${FOUR}.`
  const s = (unit as { retry_summary?: { used?: unknown; limit?: unknown } | null }).retry_summary
  if (r.state !== 'verify' || !count(s?.limit) || !count(s.used)) return null
  return `The Retry limit is ${s.limit} Retries and this round is Retry ${s.used}. If verification passes, the Unit goes on to the Merge Gate and no assessment runs. The assessment is read-only: ${READ_ONLY}`
}

/** `Ran after Round N · took D` once the assessment Card is done. */
function ranLine(a: RetryAssessmentV2 | null): string | null {
  if (a === null || a.card.status !== 'done') return null
  const took = `took ${fmtDur(a.card.active_seconds)}`
  return a.after_round === null ? `Ran \u00b7 ${took}` : `Ran after Round ${a.after_round} \u00b7 ${took}`
}

const Block = ({ k, clamp, children }: { k: string; clamp?: number; children: ReactNode }) =>
  <div className="fc2-rl-b" data-part={k}><p key="k" className="fc2-rl-k">{k}</p><p key="t" className="fc2-rl-t" data-clamp={clamp}>{children}</p></div>

/** Rows the opened row lists before pointing at the Inspector. */
export const INVENTORY_MAX = 4

/** `To fix`: the first four (`Where.` and the violation, two lines each, no finding ids), then `More in the Inspector`
 * when it lists more or the server shortened the list. No count: the served list is capped (12 rows), so only the
 * served sentence states the total. */
function Inventory({ a }: { a: RetryAssessmentV2 }) {
  const rows = a.inventory
  if (rows.length === 0) return null
  return <div className="fc2-rl-b" data-part="To fix">
    <p key="k" className="fc2-rl-k">{'To fix'}</p>
    <ul key="l" className="fc2-rl-inv">{rows.slice(0, INVENTORY_MAX).map((i, n) => <li key={String(n)}><span data-clamp={2}><b key="w">{`${i.location}.`}</b>{` ${i.violation}`}</span></li>)}</ul>
    {rows.length > INVENTORY_MAX || a.text_truncated ? <p key="m" className="fc2-rl-more">{'More in the Inspector'}</p> : null}
  </div>
}

const ago = (ms: number | null) => (ms === null ? '' : fmtAgo(new Date(ms).toISOString()))

/** The decision part: the owner's reason and age, then the outcome the assessment recommended. */
function Decided({ retry }: { retry: RetryLimitDetailV2 }) {
  const d = retry.decision
  if (d === null) return null
  const when = ago(d.decided_ms)
  const named = retry.assessment?.outcome_label ?? null
  return [<Block key="r" k={when === '' ? 'Your reason' : `Your reason \u00b7 ${when}`} clamp={3}>{d.why}</Block>,
    named === null ? null : <Block key="o" k="The assessment recommended">{named}</Block>]
}

/** The opened row's opening: the amendment Card, the sentence, when the assessment ran and the fixed explanation. */
function Opening({ unit, retry, taxonomy }: StepProps) {
  const ran = ranLine(retry.assessment)
  const said = explanation(unit, retry)
  return [
    retry.amendment === null ? null : <Amendment key="a" card={retry.amendment} taxonomy={taxonomy} />,
    <Sentence key="s" r={retry} />,
    ran === null ? null : <p key="ran" className="fc2-rl-more" data-part="ran">{ran}</p>,
    said === null ? null : <p key="x" className="fc2-rl-t" data-part="explain">{said}</p>,
  ]
}

/** The fix inventory while the owner decides and after one more Build was chosen. */
function Fixes({ retry }: { retry: RetryLimitDetailV2 }) {
  const a = retry.assessment
  if (a === null || !(retry.state === 'owner_decision' || retry.decision?.choice === 'complete_fix')) return null
  return <Inventory a={a} />
}

/** Before a decision the recommendation; then what to fix and, while an actionable decision waits, where the owner
 * makes it. */
function Advice({ unit, retry }: Omit<StepProps, 'taxonomy'>) {
  const rec = retry.decision === null ? retry.assessment?.recommendation ?? null : null
  const asks = retry.state === 'owner_decision' && unit.need?.kind === RETRY_KIND
  return [
    rec ? <Block key="rec" k="Recommendation" clamp={6}>{rec}</Block> : null,
    <Fixes key="inv" retry={retry} />,
    asks ? <Block key="c" k="Your choices">{CHOICES}</Block> : null,
  ]
}

/** The opened row, each part only when it applies (Design §3): its opening, the decision, then the advice. */
export const RetryDetail = ({ unit, retry, taxonomy }: StepProps) => [
  <Opening key="o" unit={unit} retry={retry} taxonomy={taxonomy} />,
  <Decided key="d" retry={retry} />,
  <Advice key="a" unit={unit} retry={retry} />,
]
