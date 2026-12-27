import type { PluginContext } from '@hermes/plugin-sdk'
import type { QueueReasonV2, TaxonomyResponse, UnitSummaryV2 } from '../../types/api.generated'
import { DoneSection, doneMix, splitDone } from '../../components/DoneSection'
import { ReasonSentence, parentLink } from '../../components/QueueReason'
import { Spine, spineName, unitSpine } from '../../components/Spine'
import type { Keep } from '../../components/Disclosure'

/** A served unit `state` code as words (`gate_wait` → `gate wait`). */
export const stateWords = (state: string): string => state.replace(/_/g, ' ')
/** What a unit's row reads as its state: a verified one waiting on people (`human`) reads its served badge. */
export const rowState = (unit: RowUnit): string => (unit.state === 'human' ? unit.badge ?? 'verified' : stateWords(unit.state))

/** A unit as its row reads it; `queue_reason`, `stage_hints` and `merge_state` are absent from a backend that predates them. */
export type RowUnit = Pick<UnitSummaryV2, 'key' | 'title' | 'state' | 'spine'> & { readonly queue_reason?: QueueReasonV2 | null; readonly stage_hints?: UnitSummaryV2['stage_hints']; readonly merge_state?: UnitSummaryV2['merge_state']; readonly badge?: string }
/** The served units of one workstream by key: their titles name a reason's `on` keys. */
export type Named = ReadonlyMap<string, Pick<UnitSummaryV2, 'title'>>

/** One served collection indexed by key (the first unit served under a key wins), built once per collection and shared by its rows. */
export function byUnitKey<U extends { readonly key: string }>(units: readonly U[]): ReadonlyMap<string, U> {
  const index = new Map<string, U>()
  for (const u of units) if (!index.has(u.key)) index.set(u.key, u)
  return index
}

const NONE: Named = new Map()

/** The served titles of the Units a reason names, in `on` order (a key not served here is left out). */
const reasonTitles = (reason: QueueReasonV2, units: Named): string[] =>
  reason.on.flatMap(key => { const u = units.get(key); return u === undefined ? [] : [u.title] })

/** The served reason sentence, then the served title of each Unit it names. */
export function ReasonLine({ ctx, reason, units }: { ctx: PluginContext; reason: QueueReasonV2; units: Named }) {
  return <span className="fc2-unit-reason" data-reason={reason.kind}>
    <ReasonSentence key="s" ctx={ctx} reason={reason} />
    {reasonTitles(reason, units).flatMap((t, i) => [i === 0 ? ' ' : ' \u00b7 ', <span key={String(i)} className="fc2-unit-ref">{t}</span>])}
  </span>
}

/** The name of a row's button: the whole row as read, or just its title beside a link (undefined: its own text). */
function rowName(unit: RowUnit, reason: QueueReasonV2 | null, taxonomy: TaxonomyResponse | undefined, units: Named): string | undefined {
  if (reason !== null && parentLink(reason) !== null) return undefined
  const why = reason === null ? [] : [reason.sentence, reasonTitles(reason, units).join(' \u00b7 ')]
  return [spineName(unitSpine(unit, taxonomy)), unit.title, ...why, rowState(unit)].filter(Boolean).join(' ')
}

/**
 * One unit row: the stage spine, title and served state; a click opens it in the Inspector (`current` while open). A
 * served queue reason is a second line under the title. The title is the row's button, stretched over the row under any
 * link in the reason. Every row has this one structure, so a refresh that changes its reason keeps the focused button.
 */
export function UnitRow({ ctx, unit, taxonomy, onOpen, current = false, units = NONE }: { ctx: PluginContext; unit: RowUnit; taxonomy: TaxonomyResponse | undefined; onOpen: () => void; current?: boolean; units?: Named }) {
  const reason = unit.queue_reason ?? null
  const linked = reason !== null && parentLink(reason) !== null
  const pressed = current ? 'true' : undefined
  return <li className="fc2-unit" data-unit={unit.key} data-state={unit.state}>
    <div className={linked ? 'fc2-unit-row fc2-unit-row--link' : 'fc2-unit-row'} data-current={pressed}>
      <Spine key="s" {...unitSpine(unit, taxonomy)} />
      <span key="t" className="fc2-unit-text">
        <button key="t" type="button" className="fc2-unit-title fc2-unit-open" data-action="open-unit" aria-label={rowName(unit, reason, taxonomy, units)}
          aria-current={pressed} onClick={onOpen}>{unit.title}</button>
        {reason === null ? null : <ReasonLine key="r" ctx={ctx} reason={reason} units={units} />}
      </span>
      <span key="st" className="fc2-unit-state">{rowState(unit)}</span>
    </div>
  </li>
}

type ListedUnit = RowUnit & Pick<UnitSummaryV2, 'activity'>

interface UnitListProps {
  ctx: PluginContext
  units: readonly ListedUnit[]
  /** The same collection's one key index (`byUnitKey(units)`), naming the units in reasons. */
  byKey: Named
  taxonomy: TaxonomyResponse | undefined
  /** The `Done · N` region's DOM id (unique per surface and workstream). */
  doneId: string
  current: (key: string) => boolean
  onOpen: (key: string) => void
  keep?: Keep
}

/**
 * A workstream's unit rows in served order (a Queued unit's served reason under its title, naming units of the same
 * list): those not done, then a trailing `Done · N` over the served `merged` /
 * `closed` ones (collapsed while mixed, expanded when all are done; none, no control). A new mix remounts it at its
 * default; a refresh keeps the choice.
 */
export function UnitList({ ctx, units, byKey, taxonomy, doneId, current, onOpen, keep }: UnitListProps) {
  const { rest, done } = splitDone(units)
  const mix = doneMix(units)
  const rows = (list: readonly ListedUnit[], key: string) => <ul key={key} className="fc2-units">
    {list.map(u => <UnitRow key={u.key} ctx={ctx} unit={u} taxonomy={taxonomy} units={byKey} current={current(u.key)} onOpen={() => onOpen(u.key)} />)}
  </ul>
  return <>
    {rest.length > 0 ? rows(rest, 'rest') : null}
    {mix === 'none' ? null : <DoneSection key={`done:${mix}`} id={doneId} count={done.length} defaultOpen={mix === 'all'} keep={keep?.within(`done ${mix} ${doneId}`)}>{rows(done, 'done')}</DoneSection>}
  </>
}
