import type { TaxonomyResponse, UnitSummaryV2 } from '../../types/api.generated'
import { INSPECTOR_STAGES } from '../../api/routes'
import { taxonomyLabel } from '../../api/v2'
import { Spine } from '../../components/Spine'

/** The served labels of the four unit stages (Build … Merge Gate), oldest first; raw codes until taxonomy loads. */
export const unitStageLabels = (taxonomy: TaxonomyResponse | undefined): string[] =>
  INSPECTOR_STAGES.slice(2).map(code => taxonomyLabel(taxonomy, 'stages', code))

/** A served unit `state` code as words (`gate_wait` → `gate wait`). */
export const stateWords = (state: string): string => state.replace(/_/g, ' ')

/** One unit row: the 4-dot spine, title and served state; a click opens it in the Inspector (`current` while open). */
export function UnitRow({ unit, labels, onOpen, current = false }: { unit: Pick<UnitSummaryV2, 'key' | 'title' | 'state' | 'spine'>; labels: readonly string[]; onOpen: () => void; current?: boolean }) {
  return <li className="fc2-unit" data-unit={unit.key} data-state={unit.state}>
    <button type="button" className="fc2-unit-row" data-action="open-unit" aria-current={current ? 'true' : undefined} onClick={onOpen}>
      <Spine key="s" states={unit.spine} labels={labels} />
      <span key="t" className="fc2-unit-title">{unit.title}</span>
      <span key="st" className="fc2-unit-state">{stateWords(unit.state)}</span>
    </button>
  </li>
}
