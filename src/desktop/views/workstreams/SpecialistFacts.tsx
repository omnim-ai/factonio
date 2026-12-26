// What the governing Verify round of a Unit's specialist review recorded, with the Unit's Retries: exact pins, never an
// inferred match. A pin this round did not record says so; what is current now gets a row of its own where it differs.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { KeyValue } from '../../components/KeyValue'
import { shortSha } from '../../pure/formatters'
import type { RetrySummaryV2, SpecialistReviewV2, SpecialistRoundV2, UnitDetailV2 } from '../../types/api.generated'
import { useRepoOptions } from './data'
import { NOT_RECORDED } from './SpecialistAttempts'

const isCount = (v: unknown): v is number => Number.isSafeInteger(v) && Number(v) >= 0

/** `U of L used · R remaining`. Past the limit an owner decision opened a fresh one, whose rest is not served. */
export function retriesText(served: RetrySummaryV2 | null | undefined, policyLimit: unknown): string {
  if (served === undefined) return NOT_RECORDED
  const used = served === null ? 0 : served.used  // null: no Retry used
  const limit = served === null ? policyLimit : served.limit
  if (!isCount(used)) return NOT_RECORDED
  if (!isCount(limit)) return `${used} used \u00b7 maximum ${NOT_RECORDED}`
  return used > limit ? `${used} used \u00b7 limit ${limit} \u00b7 remaining ${NOT_RECORDED}` : `${used} of ${limit} used \u00b7 ${limit - used} remaining`
}

/** The Unit's Retries; its Repository's served maximum while it used none (`retry_summary` is null then). */
function Retries({ ctx, unit, repo }: { ctx: PluginContext; unit: UnitDetailV2; repo: string | null }) {
  const policy = useRepoOptions(ctx).find(r => repo !== null && (r.slug === repo || r.repo === repo))
  const limit = (policy?.max_retries as { effective?: unknown } | undefined)?.effective
  return <span className="fc2-help fc2-sr-retries">{`Unit Retries: ${retriesText(unit.retry_summary, limit)}`}</span>
}

type Row = readonly [string, ReactNode]
const exact = (v: string | null | undefined): ReactNode => (v ? <code className="fc2-mono">{v}</code> : NOT_RECORDED)
/** What is current now, where it is known and is not what the round recorded. */
const now = (term: string, recorded: string | null, current: string | null): Row[] => (current === null || current === recorded ? [] : [[term, exact(current)]])

const pinRows = (round: SpecialistRoundV2, review: SpecialistReviewV2): Row[] => [
  ['Head', exact(round.head_sha)], ...now('Current head', round.head_sha, review.head_sha),
  ['Base branch', round.base_branch ?? NOT_RECORDED], ...now('Current base branch', round.base_branch, review.base_branch),
  ['Recorded diff base', exact(round.diff_base_sha)],
  ['Required revision', exact(round.policy_revision)], ...now('Current required revision', round.policy_revision, review.policy_revision),
  ['Mechanical Verification', exact(round.mechanical_verify_decision_id)],
]

/** An older server's `Round N · head … · required revision …`; with no round, `No round` and no head. */
function BriefFacts({ review }: { review: SpecialistReviewV2 }) {
  const round = review.round
  const facts = round === null
    ? ['No round']
    : [round.index === null ? 'Round' : `Round ${round.index}`, ...(round.head_sha === null ? [] : [`head ${shortSha(round.head_sha)}`])]
  if (review.policy_revision !== null) facts.push(`required revision ${shortSha(review.policy_revision)}`)
  return <p className="fc2-facts">{facts.map(f => <span key={f}>{f}</span>)}</p>
}

const roundName = (round: SpecialistRoundV2 | null): string => {
  if (round === null) return 'Governing Verify round: No round'
  return round.index === null ? 'Governing Verify round (index not recorded)' : `Governing Verify round ${round.index}`
}

interface FactsProps {
  ctx: PluginContext; review: SpecialistReviewV2; unit: UnitDetailV2
  /** The Repository whose Retry limit counts. */
  repo: string | null
  /** This server takes reruns. */
  capable: boolean
}

/** An earlier round never stands in for a missing governing one. */
export function SpecialistFacts({ ctx, review, unit, repo, capable }: FactsProps) {
  const { round } = review
  const older = round === null ? !capable : (round as Partial<SpecialistRoundV2>).diff_base_sha === undefined
  if (older) return <BriefFacts review={review} />
  return <div className="fc2-sr-facts" data-part="governing-round">
    <p key="h" className="fc2-sr-gov">
      <span key="n" className="fc2-sr-gov-n">{roundName(round)}</span>
      {round === null ? null : <code key="i" className="fc2-mono">{round.id}</code>}
      <Retries key="r" ctx={ctx} unit={unit} repo={repo} />
    </p>
    <KeyValue key="kv" rows={round === null ? [['Required revision', exact(review.policy_revision)]] : pinRows(round, review)} />
  </div>
}
