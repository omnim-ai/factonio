// The Unit head's third line: the one home of its round and retry counts, on a closed and an open Unit alike, from
// the served `retry_summary` (the list summary: no detail read). `Round N · Retries U of L` through the limit,
// `Round N · Retries U · limit L` past it, `Round N · Retries U` without a known limit, each with one mark per served
// round, oldest first (zero Retries included: restarts are counted under their stage row); nothing on a clean first
// pass. An older backend without the field: only an open Unit says `Round N of M` (served `retry`) or `Round N`; never a count or a mark.
import { StateGlyph, stageStateWord } from '../../components/Spine'
import type { RetrySummaryV2, UnitDetailV2, UnitSummaryV2 } from '../../types/api.generated'

const count = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0

/** The served summary when well formed (`null`: served, nothing to count; `undefined`: not served or malformed). */
function servedSummary(unit: UnitSummaryV2): RetrySummaryV2 | null | undefined {
  const s: unknown = (unit as { retry_summary?: unknown }).retry_summary
  if (s === null) return null
  if (typeof s !== 'object' || s === undefined) return undefined
  const { used, limit, rounds, reruns } = s as Record<string, unknown>
  const ok = count(used) && count(reruns) && (limit === null || count(limit)) && Array.isArray(rounds) && rounds.every(r => typeof r === 'string')
  return ok ? s as RetrySummaryV2 : undefined
}

/** The current round's pending mark is a wait; an earlier round's is a result that was never recorded. */
function Marks({ rounds }: { rounds: RetrySummaryV2['rounds'] }) {
  const hint = (i: number) => (i === rounds.length - 1 ? 'waiting' : undefined)
  const said = `Rounds, oldest to newest: ${rounds.map((r, i) => `${i + 1} ${stageStateWord(r, hint(i))}`).join(', ')}`
  return <span className="fc2-rt-marks" role="img" aria-label={said} title={said}>
    {rounds.map((r, i) => <StateGlyph key={String(i)} state={r} hint={hint(i)} />)}
  </span>
}

function Retries({ s, n }: { s: RetrySummaryV2; n: number }) {
  const tally = s.limit === null ? <b key="u">{String(s.used)}</b>
    : s.used > s.limit ? [<b key="u">{String(s.used)}</b>, ' \u00b7 limit ', <b key="l">{String(s.limit)}</b>]
      : <b key="u">{`${s.used} of ${s.limit}`}</b>
  return <p className="fc2-rt" data-count="retries">
    <span key="t">{'Round '}<b key="n">{String(n)}</b>{' \u00b7 Retries '}{tally}</span>
    <Marks key="m" rounds={s.rounds} />
  </p>
}

/** An older backend's open Unit: its served `retry` round (and maximum), else its served round count past one. */
function LegacyRound({ detail }: { detail: UnitDetailV2 | undefined }) {
  const r = detail?.retry ?? null
  const rounds = Array.isArray(detail?.rounds) ? detail.rounds.length : 0
  const text = r !== null && count(r.round) ? (r.max_rounds === null ? String(r.round) : `${r.round} of ${r.max_rounds}`) : rounds > 1 ? String(rounds) : null
  if (text === null) return null
  return <p className="fc2-rt" data-count="round"><span>{'Round '}<b>{text}</b></span></p>
}

/** The line; `detail` is the open Unit's served detail (undefined while closed or loading). */
export function RetryLine({ unit, detail }: { unit: UnitSummaryV2; detail: UnitDetailV2 | undefined }) {
  const s = servedSummary(unit)
  if (s === undefined) return <LegacyRound detail={detail} />
  if (s === null) return null
  const n = s.rounds.length > 0 ? s.rounds.length : 1
  return <Retries s={s} n={n} />
}
