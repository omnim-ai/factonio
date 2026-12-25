// A Card's or receipt's served run history: the one quiet counts line under a stage row, the crash-stop sentence and
// the Inspector's ordered earlier runs. Renders served fields only; nothing here counts runs.
import type { ReactNode } from 'react'
import { fmtDur, plural } from '../pure/formatters'
import type { CardV2, EarlierRunV2, RunCountsV2 } from '../types/api.generated'
import { StateMark, ToneGlyph } from './Cell'
import { displayView } from './Spine'

const isCount = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0

/** A stage row's served `run_counts` as its sentence and its compact form (which abbreviates thousands), positive terms
 * only; null when all are zero, or when they are absent or invalid. */
function runCountsText(served: unknown, verification: boolean): { full: string; short: string } | null {
  if (typeof served !== 'object' || served === null) return null
  const { restarts, crashed, waits } = served as Partial<RunCountsV2>
  if (!isCount(restarts) || !isCount(crashed) || !isCount(waits)) return null
  const short = (n: number, one: string, many: string) => (n < 1000 ? plural(n, one, many) : `${Math.floor(n / 1000)}k ${many}`)
  const terms: [number, string, string][] = [
    [restarts, `${verification ? 'Reran' : 'Restarted'} ${restarts}\u00d7`, verification ? short(restarts, 'rerun', 'reruns') : short(restarts, 'restart', 'restarts')],
    [crashed, `${crashed} crashed`, short(crashed, 'crash', 'crashes')],
    [waits, `${waits} waited for you`, short(waits, 'wait', 'waits')],
  ]
  const shown = terms.filter(([n]) => n > 0)
  return shown.length === 0 ? null : { full: shown.map(t => t[1]).join(' \u00b7 '), short: shown.map(t => t[2]).join(' \u00b7 ') }
}

/** Why the dispatcher stopped a Card, from its served `crash_stop`; null without one. */
function crashStopText(served: unknown, work: string): string | null {
  const n = typeof served === 'object' && served !== null ? (served as { crashes?: unknown }).crashes : null
  if (!isCount(n) || n === 0) return null
  return `The worker crashed ${n === 1 ? '' : `${n} times in a row `}without completing the ${work}. Unblock the Card to run it again.`
}

/** The counts line. The compact form is CSS content shown only where the sentence does not fit, so the sentence is the
 * one text assistive technology reads and the tooltip shows. */
export function RunCountsLine({ counts, verification }: { counts: unknown; verification: boolean }) {
  const text = runCountsText(counts, verification)
  if (text === null) return null
  return <span className="fc2-rc" title={text.full}><span className="fc2-rc-in" data-short={text.short}><span className="fc2-rc-full">{text.full}</span></span></span>
}

/** Why a Card is blocked, when the dispatcher stopped it after crashes; `work`: what it did not complete. */
export function CrashStop({ stop, work }: { stop: unknown; work: string }) {
  const text = crashStopText(stop, work)
  return text === null ? null : <span className="fc2-stop" data-part="crash-stop">{text}</span>
}

/** One earlier execution: its toned glyph, neutral words and time (`0s` is real; unknown is `—`). */
export function PastRun({ glyph, children, secs }: { glyph: ReactNode; children: ReactNode; secs: number | null }) {
  return <li className="fc2-past">
    {glyph}
    <span key="w">{children}</span>
    {secs === null ? <span key="t" className="fc2-timer" data-live="false" role="img" aria-label="Duration unavailable">{'\u2014'}</span> : <span key="t" className="fc2-timer" data-live="false">{fmtDur(secs)}</span>}
  </li>
}

/** What an earlier run waited for (a question, a dependency), else its served tone. */
const RunGlyph = ({ run }: { run: EarlierRunV2 }) => {
  const view = displayView(run.display_status)
  return view === null ? <ToneGlyph tone={run.tone} /> : <StateMark view={view} />
}

/** Every earlier run of a Card, oldest first (an older backend serves none). */
export function EarlierRuns({ card }: { card: CardV2 | undefined }) {
  const runs: readonly EarlierRunV2[] = Array.isArray(card?.earlier_runs) ? card.earlier_runs : []
  if (card === undefined || runs.length === 0) return null
  return <ol className="fc2-pasts" aria-label={`Earlier runs of ${card.title}, oldest first`}>
    {runs.map((r, i) => <PastRun key={String(i)} glyph={<RunGlyph run={r} />} secs={r.active_seconds}>{r.label}</PastRun>)}
  </ol>
}
