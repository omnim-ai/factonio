import { host } from '../../api/runtime'
import { PHASE_ORDER } from '../../pure/constants'
import { auxModelRoute, hasCustomModelSource, isStandardModelSource, phaseDisplayLabel } from '../../pure/formatters'
import { formatSlotModelLabel } from '../../pure/summaries'
import type { Dict, PhaseModel } from '../../types/domain'

export function PhaseModelsTable({ models }: { models: Dict<PhaseModel> | null | undefined }) {
  const map: Dict<PhaseModel> = models || {}
  const showSource = hasCustomModelSource(map)
  return <table className="fc-table fc-models" data-source-col={String(showSource)}>
    <thead>
      <tr>
        <th key="p">{'Phase'}</th>
        <th key="m">{'Provider / Model'}</th>
        {showSource ? <th key="s">{'Source'}</th> : null}
        <th key="c"><span className="fc-sr">{'Configure'}</span></th>
      </tr>
    </thead>
    <tbody>
      {PHASE_ORDER.map(phase => {
          const info: PhaseModel = map[phase] || {}
          const custom = !isStandardModelSource(phase, info.source)
          const label = formatSlotModelLabel(phase, info)
          // The opt-in Summary slot has no profile fallback: unset reads as a quiet dashed `Off` pill.
          return <tr key={phase}>
            <td key="p" className="fc-mono">{phaseDisplayLabel(phase)}</td>
            <td key="m" className="fc-mono" data-unset={info.model ? undefined : 'true'} data-off={label.off ? 'true' : undefined} title={info.source || (label.off ? 'off' : 'profile default')}>
              {label.off ? <span className="fc-model-off">{label.text}</span> : label.text}
            </td>
            {showSource
                ? <td key="s" className="fc-mono fc-models-src" data-custom={String(custom)}>{info.source || '—'}</td>
                : null}
            <td key="c" className="fc-act">
              <button type="button" className="fc-btn fc-btn--s" title={`Configure the ${phaseDisplayLabel(phase)} phase model in Auxiliary Models`} aria-label={`Configure ${phaseDisplayLabel(phase)} model`} onClick={() => host.navigate(auxModelRoute(phase))}>
                {'Configure'}
                <span className="fc-ext-cue" aria-hidden="true">{'↗'}</span>
              </button>
            </td>
          </tr>
        })}
    </tbody>
  </table>
}
