// What a Unit's detail in `Work` says beside its stages: rounds and work time, why it waits, every round in one fold, and what
// the Retry assessment found.
import type { PluginContext } from '@hermes/plugin-sdk'
import { useActionExecutor } from '../../api/actions'
import { useCardClock } from '../../api/clock'
import { useFocusWhen } from '../../api/host'
import { RETRY_STAGE, isUnknownStage } from '../../api/routes'
import { Disclosure } from '../../components/Disclosure'
import { fmtDur, plural } from '../../pure/formatters'
import type { UnitDetailV2, WorkUnitRefV2 } from '../../types/api.generated'
import { servedRetryDetail } from '../rail/RetryStage'
import type { Place } from '../work/visits'
import { RetryPanel, retryHistory } from './RetryPanel'
import { RoundList } from './Rounds'
import type { Go, WsRoute } from './route'
import type { Named } from './UnitRow'
import { ReasonLine } from './UnitRow'

/** The served timers: finished work, plus each run still open since its anchor. */
function WorkTime({ unit }: { unit: UnitDetailV2 }) {
  const live = unit.live_anchors_ms
  const now = useCardClock(live.length > 0)
  if (unit.active_seconds === null) return <span>{'Work time unknown'}</span>
  const secs = live.reduce((sum, at) => sum + Math.max(0, (now - at) / 1000), unit.active_seconds)
  return <span>{`${fmtDur(secs)} work${unit.rounds.length > 1 ? ' in the newest round' : ''}`}</span>
}

export const UnitMeta = ({ unit }: { unit: UnitDetailV2 }) => <>
  <span key="n" className="fc2-help" data-part="rounds">{plural(unit.rounds.length, 'round', 'rounds')}</span>
  <span key="t" className="fc2-help" data-part="work-time"><WorkTime unit={unit} /></span>
</>

/** The served blocked reason of a Unit; none once one of its items was decided here, until this read is made again. */
export function useBlockedReason(ctx: PluginContext): (entry: WorkUnitRefV2 | undefined) => string | null {
  const executor = useActionExecutor(ctx)
  return entry => (entry === undefined || entry.item_ids.some(id => executor.decided(id)) ? null : entry.blocked_reason)
}

/** Why the Unit waits: its served blocked reason, and its queue reason with the Units it names. */
export function WaitLines({ ctx, unit, entry, units }: { ctx: PluginContext; unit: UnitDetailV2; entry: WorkUnitRefV2 | undefined; units: Named }) {
  const blocked = useBlockedReason(ctx)(entry)
  return <>
    {blocked === null ? null : <p key="b" className="fc2-wait" data-part="blocked-reason">{blocked}</p>}
    {unit.queue_reason == null ? null : <p key="q" className="fc2-wait"><ReasonLine ctx={ctx} reason={unit.queue_reason} units={units} /></p>}
  </>
}

export function AllRounds({ unit, place }: { unit: UnitDetailV2; place: Place }) {
  const name = `rounds\u0000${unit.key}`
  const open = place.fold(name) ?? false
  const entry = retryHistory(unit)
  return <section className="fc2-sec fc2-wfold" data-section="history">
    <Disclosure id="fc2-all-rounds" open={open} onToggle={() => place.onFold(name, !open)}
      summary={<><span key="t" className="fc2-wfold-title">{'All rounds'}</span><span key="n" className="fc2-wrow-n">{String(unit.rounds.length)}</span></>}>
      {unit.rounds.length > 0 || entry !== null ? <RoundList rounds={unit.rounds} entry={entry} newestFirst /> : <p className="fc2-help">{'No cards yet. Cards appear when Build starts.'}</p>}
    </Disclosure>
  </section>
}

/** The Retry assessment; a link to it (`stage=retry_limit`) brings it into view with focus, unless it names a section that is here. */
export function RetryFindings({ unit, place }: { unit: UnitDetailV2; place: Place }) {
  const isNamed = place.link?.stage === RETRY_STAGE && (place.link.section === RETRY_STAGE || unit.specialist_review == null)
  const ref = useFocusWhen<HTMLElement>(isNamed ? place.link : undefined)
  const served = servedRetryDetail(unit)
  if (served === null) return null
  return <section ref={ref} className="fc2-sec" tabIndex={-1} aria-labelledby="fc2-retry-h" data-section="retry-assessment">
    <h3 key="h" id="fc2-retry-h" className="fc2-sec-head">{served.assessment === null ? 'Retry assessment' : 'What the Retry assessment found'}</h3>
    <RetryPanel key="p" unit={unit} keep={place} />
  </section>
}

const FRAMING: ReadonlySet<string> = new Set(['define', 'design'])

interface NoteProps { route: WsRoute; go: Go; unit: UnitDetailV2 | null; stages: readonly string[] }

const NO_STAGE = 'That stage is not known here.'

/** Why the linked stage is not shown here; null when it is, or none is linked. */
function stageDoubt(stage: string | null, unit: UnitDetailV2 | null, stages: readonly string[]): string | null {
  if (stage === null) return isUnknownStage() ? NO_STAGE : null
  if (unit === null) return FRAMING.has(stage) ? null : 'Stages belong to a Unit. Open one below to see its stages.'
  if (FRAMING.has(stage)) return 'Define and Design belong to the Workstream, not to one Unit.'
  if (stage === RETRY_STAGE) return servedRetryDetail(unit) === null ? 'This Unit has no Retry assessment.' : null
  return stages.includes(stage) ? null : NO_STAGE
}

/** A linked stage this detail has no place for: what is shown instead, and the way to where it is. */
export function StageNote({ route: { stage }, go, unit, stages }: NoteProps) {
  const said = stageDoubt(stage, unit, stages)
  if (said === null) return null
  return <div className="fc2-note fc2-read-note" role="status" data-part="stage-note">
    <span key="t">{said}</span>
    {unit !== null && stage !== null && FRAMING.has(stage)
      ? <button key="u" type="button" className="fc2-link" data-action="open-framing" onClick={() => go({ unit: null, stage })}>{'Open it in the Workstream'}</button>
      : <button key="c" type="button" className="fc2-link" data-action="clear-stage" onClick={() => go({ stage: null })}>{unit === null ? 'Dismiss' : 'Show the current stage'}</button>}
  </div>
}
