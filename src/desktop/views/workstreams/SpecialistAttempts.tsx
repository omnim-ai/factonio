// The served attempts of one specialist reviewer, as text: which one counts, why it was asked for, and the earlier ones,
// oldest first. Nothing served is `Not recorded`; an attempt without findings never reads as passed.
import type { ReactNode } from 'react'
import { Disclosure } from '../../components/Disclosure'
import type { Keep } from '../../components/Disclosure'
import { trailMs } from '../../pure/formatters'
import type { SpecialistAttemptV2, SpecialistReviewerV2 } from '../../types/api.generated'

export const NOT_RECORDED = 'Not recorded'
export const INITIAL = 'Initial review'

const STATES: Readonly<Record<string, string>> = {
  pending: 'Running', not_started: 'Not started', missing: 'No result', stale: 'Stale', crashed: 'Crashed', malformed: 'Unreadable',
  pass: 'Passed', reject: 'Rejected', inconclusive: 'Inconclusive',
}
const ACTORS: Readonly<Record<string, string>> = { human: 'Owner', cli: 'Owner (CLI)', orchestrator: 'Orchestrator', system: 'System' }
const text = (v: unknown): string | null => (typeof v === 'string' && v.trim() !== '' ? v : null)
const named = (names: Readonly<Record<string, string>>, v: unknown): string | null =>
  (typeof v === 'string' && Object.hasOwn(names, v) ? names[v] ?? null : null)
const isOrdinal = (v: unknown): v is number => Number.isSafeInteger(v) && Number(v) > 0

const UTC = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: 'UTC' })
/** `18 Dec 2026, 10:12 UTC`. */
function stamp(ts: string | null): string | null {
  const ms = trailMs(ts)
  return ms === null ? null : `${UTC.format(ms)} UTC`
}

const actor = (a: SpecialistAttemptV2): string | null => named(ACTORS, a.actor) ?? text(a.actor)
/** Only the first request is an initial review; a later one without a recorded reason says so. */
const whyOf = (a: SpecialistAttemptV2): string => text(a.why) ?? (a.attempt === 1 ? INITIAL : NOT_RECORDED)

/** The served attempts (none from an older server). */
function attemptsOf(r: SpecialistReviewerV2): readonly SpecialistAttemptV2[] {
  const served: unknown = (r as Partial<SpecialistReviewerV2>).attempts
  if (!Array.isArray(served)) return []
  return (served as unknown[]).filter((a): a is SpecialistAttemptV2 => typeof a === 'object' && a !== null && isOrdinal((a as { attempt?: unknown }).attempt))
}

/** The served ordinal that counts; null when none is served. */
const controllingOf = (r: SpecialistReviewerV2): number | null => (isOrdinal(r.controlling_attempt) ? r.controlling_attempt : null)

function controllingAttempt(r: SpecialistReviewerV2): SpecialistAttemptV2 | null {
  const n = controllingOf(r)
  return n === null ? null : attemptsOf(r).find(a => a.attempt === n) ?? null
}

/** `Controlling · Attempt N`, in an earlier round `Attempt N · controlled this round`; nothing from an older server. */
export function Controlling({ r, past }: { r: SpecialistReviewerV2; past: boolean }) {
  const n = controllingOf(r)
  if (n === null && attemptsOf(r).length === 0) return null
  const which = n === null ? 'Attempt unknown' : `Attempt ${n}`
  return <span className="fc2-help fc2-sr-ctl">{past ? `${which} \u00b7 controlled this round` : `Controlling \u00b7 ${which}`}</span>
}

const Line = ({ term, children }: { term: string; children: ReactNode }) =>
  <p className="fc2-sr-text"><span key="t" className="fc2-sr-term">{`${term}: `}</span>{children}</p>

/** Why the attempt that counts was asked for, once it is a rerun. */
export function RerunWhy({ r }: { r: SpecialistReviewerV2 }) {
  const a = controllingAttempt(r)
  return a === null || a.attempt === 1 ? null : <Line term="Why">{whyOf(a)}</Line>
}

/** The attempt that counts, as Details rows; none from an older server. */
export function attemptRows(r: SpecialistReviewerV2): (readonly [string, ReactNode])[] {
  const a = controllingAttempt(r)
  if (a === null) return []
  const rows = [['Recorded', stamp(a.ts) ?? NOT_RECORDED], ['Actor', actor(a) ?? NOT_RECORDED], ['Verdict', text(a.verdict) ?? NOT_RECORDED], ['Why', whyOf(a)]] as const
  return rows.map(([term, value]) => [term, <span key={term} className="fc2-sr-text">{value}</span>] as const)
}

function Findings({ found, name }: { found: unknown; name: string }) {
  if (!Array.isArray(found) || found.length === 0) return <Line term="Findings">{Array.isArray(found) ? 'None recorded' : NOT_RECORDED}</Line>
  const list = found.map(f => text(f) ?? NOT_RECORDED)
  if (list.length === 1) return <Line term="Finding">{list[0]}</Line>
  return <>
    <Line key="t" term="Findings">{String(list.length)}</Line>
    <ul key="l" className="fc2-sr-findings" aria-label={name}>{list.map((f, i) => <li key={String(i)} className="fc2-sr-text">{f}</li>)}</ul>
  </>
}

function Attempt({ a, of }: { a: SpecialistAttemptV2; of: string }) {
  const facts = [`Card ${text(a.card_id) ?? NOT_RECORDED}`, stamp(a.ts) ?? `Time ${NOT_RECORDED}`, actor(a) ?? `Actor ${NOT_RECORDED}`]
  return <li className="fc2-sr-att" data-attempt={a.attempt} data-state={a.state}>
    <p key="h" className="fc2-sr-att-h">{`Attempt ${a.attempt} \u00b7 ${named(STATES, a.state) ?? 'Unknown'}`}</p>
    <p key="m" className="fc2-help">{facts.join(' \u00b7 ')}</p>
    <Line key="w" term="Why">{whyOf(a)}</Line>
    <Line key="v" term="Verdict">{text(a.verdict) ?? NOT_RECORDED}</Line>
    <Line key="r" term="Reason">{text(a.reason) ?? NOT_RECORDED}</Line>
    <Findings key="f" found={a.findings} name={`Findings of ${of}, Attempt ${a.attempt}`} />
  </li>
}

/** `Previous attempts (N)`, closed; only when there are any. `of`: the reviewer, and its round for an earlier one. */
export function PreviousAttempts({ id, r, of, keep }: { keep: Keep; id: string; r: SpecialistReviewerV2; of: string }) {
  const previous = attemptsOf(r).filter(a => a.attempt !== controllingOf(r))
  if (previous.length === 0) return null
  return <Disclosure id={`${id}-attempts`} keep={keep} summary={<span className="fc2-help">{`Previous attempts (${previous.length})`}<span key="o" className="fc2-sr-only">{` of ${of}`}</span></span>}>
    <ol className="fc2-sr-atts">{previous.map(a => <Attempt key={String(a.attempt)} a={a} of={of} />)}</ol>
  </Disclosure>
}
