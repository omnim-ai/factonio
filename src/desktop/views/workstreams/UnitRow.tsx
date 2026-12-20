import type { QueueReasonV2, TaxonomyResponse, UnitSummaryV2 } from '../../types/api.generated'
import { INSPECTOR_STAGES } from '../../api/routes'
import { taxonomyLabel } from '../../api/v2'
import { DoneSection, doneMix, splitDone } from '../../components/DoneSection'
import { Spine } from '../../components/Spine'
import { ReasonSentence, parentOf, parentUnitKey } from '../../components/StackReason'

/** The served labels of the four unit stages (Build … Merge Gate), oldest first; raw codes until taxonomy loads. */
export const unitStageLabels = (taxonomy: TaxonomyResponse | undefined): string[] =>
  INSPECTOR_STAGES.slice(2).map(code => taxonomyLabel(taxonomy, 'stages', code))

/** A served unit `state` code as words (`gate_wait` → `gate wait`). */
export const stateWords = (state: string): string => state.replace(/_/g, ' ')

/** A unit as its row reads it; `queue_reason` is absent from a backend that predates it. */
export type RowUnit = Pick<UnitSummaryV2, 'key' | 'title' | 'state' | 'spine'> & { readonly queue_reason?: QueueReasonV2 | null }
/** The served units of one workstream by key: their titles name a reason's `on` keys. */
export type Named = ReadonlyMap<string, Pick<UnitSummaryV2, 'title'>>

/** One served collection indexed by key (the first unit served under a key wins), built once per collection and shared by its rows. */
export function byUnitKey<U extends { readonly key: string }>(units: readonly U[]): ReadonlyMap<string, U> {
  const index = new Map<string, U>()
  for (const u of units) if (!index.has(u.key)) index.set(u.key, u)
  return index
}

const NONE: Named = new Map()

/** Where a reason's links lead: `onChange` hands a served Change URL to the host, `onGo` opens a served Unit. */
export interface ReasonLinks { onChange: (url: string) => void; onGo: (key: string) => void }

/**
 * The served reason sentence, then the served title of each Unit it names in `on` order (a key not served here is left
 * out). With `links`, a stack parent's reference opens its Change and its parent Unit (when served here) is a link.
 */
export function ReasonLine({ reason, units, links }: { reason: QueueReasonV2; units: Named; links?: ReasonLinks | undefined }) {
  const titles = reason.on.flatMap(key => { const u = units.get(key); return u === undefined ? [] : [u.title] })
  const key = links === undefined ? null : parentUnitKey(reason)
  const parent = key === null ? undefined : units.get(key)
  return <span className="fc2-unit-reason" data-reason={reason.kind}>
    {links === undefined ? reason.sentence : <ReasonSentence key="s" reason={reason} onOpenChange={links.onChange} />}
    {titles.flatMap((t, i) => [i === 0 ? ' ' : ' \u00b7 ', <span key={String(i)} className="fc2-unit-ref">{t}</span>])}
    {key === null || parent === undefined || links === undefined ? null : [' ', <button key="u" type="button" className="fc2-link fc2-unit-ref"
      data-action="go-unit" data-unit={key} onClick={() => links.onGo(key)}>{parent.title}</button>]}
  </span>
}

/**
 * One unit row: the 4-dot spine, title and served state; a click opens it in the Inspector (`current` while open). A
 * served queue reason is a second line under the title; one with a stack parent link (`links`) is a sibling line under
 * the row button instead, so its links never nest in it.
 */
export function UnitRow({ unit, labels, onOpen, current = false, units = NONE, links }: { unit: RowUnit; labels: readonly string[]; onOpen: () => void; current?: boolean; units?: Named; links?: ReasonLinks | undefined }) {
  const reason = unit.queue_reason ?? null
  if (reason !== null && links !== undefined && parentOf(reason) !== null) {
    return <li className="fc2-unit" data-unit={unit.key} data-state={unit.state} data-linked="true">
      <button key="b" type="button" className="fc2-unit-row" data-action="open-unit" aria-current={current ? 'true' : undefined} onClick={onOpen}>
        <Spine key="s" states={unit.spine} labels={labels} />
        <span key="t" className="fc2-unit-title">{unit.title}</span>
        <span key="st" className="fc2-unit-state">{stateWords(unit.state)}</span>
      </button>
      <div key="r" className="fc2-unit-after">
        <Spine key="s" states={unit.spine} labels={labels} />
        <ReasonLine key="r" reason={reason} units={units} links={links} />
      </div>
    </li>
  }
  return <li className="fc2-unit" data-unit={unit.key} data-state={unit.state}>
    <button type="button" className="fc2-unit-row" data-action="open-unit" aria-current={current ? 'true' : undefined} onClick={onOpen}>
      <Spine key="s" states={unit.spine} labels={labels} />
      {reason === null
        ? <span key="t" className="fc2-unit-title">{unit.title}</span>
        : <span key="t" className="fc2-unit-text">
          <span key="t" className="fc2-unit-title">{unit.title}</span>
          <ReasonLine key="r" reason={reason} units={units} />
        </span>}
      <span key="st" className="fc2-unit-state">{stateWords(unit.state)}</span>
    </button>
  </li>
}

type ListedUnit = RowUnit & Pick<UnitSummaryV2, 'activity'>

interface UnitListProps {
  units: readonly ListedUnit[]
  /** The same collection's one key index (`byUnitKey(units)`), naming the units in reasons. */
  byKey: Named
  labels: readonly string[]
  /** The `Done · N` region's DOM id (unique per surface and workstream). */
  doneId: string
  current: (key: string) => boolean
  onOpen: (key: string) => void
  /** Hands a stack parent's served Change URL to the host (its parent Unit opens with `onOpen`); none: plain text. */
  onChange?: (url: string) => void
}

/**
 * A workstream's unit rows in served order (a Queued unit's served reason under its title, naming units of the same
 * list): those not done, then a trailing `Done · N` over the served `merged` /
 * `closed` ones (collapsed while mixed, expanded when all are done; none, no control). A new mix remounts it at its
 * default; a refresh keeps the choice.
 */
export function UnitList({ units, byKey, labels, doneId, current, onOpen, onChange }: UnitListProps) {
  const { rest, done } = splitDone(units)
  const mix = doneMix(units)
  const links = onChange === undefined ? undefined : { onChange, onGo: onOpen }
  const rows = (list: readonly ListedUnit[], key: string) => <ul key={key} className="fc2-units">
    {list.map(u => <UnitRow key={u.key} unit={u} labels={labels} units={byKey} current={current(u.key)} onOpen={() => onOpen(u.key)} links={links} />)}
  </ul>
  return <>
    {rest.length > 0 ? rows(rest, 'rest') : null}
    {mix === 'none' ? null : <DoneSection key={`done:${mix}`} id={doneId} count={done.length} defaultOpen={mix === 'all'}>{rows(done, 'done')}</DoneSection>}
  </>
}
