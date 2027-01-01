// Define and Design in a Workstream's detail in `Work`: one disclosure each under its Units, holding that step's Cards, Arenas
// and, on Design, the served decisions no pending item above offers.
import type { PluginContext } from '@hermes/plugin-sdk'
import { useFocusWhen } from '../../api/host'
import { Disclosure } from '../../components/Disclosure'
import { FramingGlyph } from '../../components/Spine'
import type { ActionV2, FramingStepV2, WorkstreamDetailResponse } from '../../types/api.generated'
import type { Place } from '../work/visits'
import { Actions, FramingPanel, FramingSub, useDesignReceipt } from './StagePanels'

interface Props {
  readonly ctx: PluginContext
  readonly detail: WorkstreamDetailResponse
  readonly steps: readonly FramingStepV2[]
  readonly place: Place
  /** The Workstream's served actions that no pending item above offers. */
  readonly actions: readonly ActionV2[]
}

function Step({ ctx, detail, step, place, actions }: Omit<Props, 'steps'> & { step: FramingStepV2 }) {
  const changes = step.phase === 'define' ? detail.actions.filter(a => a.kind === 'change_plan') : []
  const decides = step.phase === 'design' && actions.some(a => a.enabled && a.kind === 'decide')
  const receipt = useDesignReceipt(ctx, detail.workstream, step)
  const open = place.fold(step.phase) ?? (decides || receipt !== undefined)
  // By `stage`: a Workstream has none of the sections a link's `section` names.
  const ref = useFocusWhen<HTMLDivElement>(open && place.link?.stage === step.phase ? place.link : undefined)
  return <div ref={ref} className="fc2-wfold" tabIndex={-1} role="group" aria-label={step.label} data-section={step.phase}>
    <Disclosure id={`fc2-before-${step.phase}`} open={open} onToggle={() => place.onFold(step.phase, !open)}
      summary={<><span key="g" className="fc2-spine"><FramingGlyph status={step.status} /></span><span key="t" className="fc2-wfold-title">{step.label}</span><span key="s" className="fc2-wrow-n"><FramingSub step={step} /></span></>}>
      <FramingPanel ctx={ctx} detail={{ ...detail, actions: [...actions] }} step={step} item={undefined} />
    </Disclosure>
    {changes.length > 0 ? <Actions key="plan" ctx={ctx} actions={changes} /> : null}
  </div>
}

export const BeforeBuild = ({ steps, ...p }: Props) => <section className="fc2-sec" aria-labelledby="fc2-before-h" data-section="before-build">
  <h3 key="h" id="fc2-before-h" className="fc2-sec-head">{'Before Build'}</h3>
  {steps.map(s => <Step key={s.phase} step={s} {...p} />)}
</section>
