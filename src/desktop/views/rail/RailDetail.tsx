import type { PluginContext } from '@hermes/plugin-sdk'
import { pageHref } from '../../api/routes'
import { ScreenState } from '../../components/ScreenState'
import { Spine } from '../../components/Spine'
import { fmtDur } from '../../pure/formatters'
import type { InboxItemV2, StageV2, TaxonomyResponse } from '../../types/api.generated'
import { NavLink } from './NavLink'
import { kindLabel, useWorkstreamDetail } from './railData'

function stageTime(s: StageV2): string {
  if (s.started_ms === null) return ''
  if (s.ended_ms === null) return s.status === 'running' ? 'running' : ''
  return fmtDur((s.ended_ms - s.started_ms) / 1000)
}

function Stages({ stages }: { stages: readonly StageV2[] }) {
  return <ol className="fc2-rd-stages" aria-label="Stages, oldest to newest">
    {stages.map(s => <li key={s.stage} data-stage={s.stage}>
      <Spine key="g" states={[s.status]} labels={[s.label]} />
      <span key="l" className="fc2-rd-label">{s.label}</span>
      <span key="t" className="fc2-rd-time">{stageTime(s)}</span>
    </li>)}
  </ol>
}

export interface DetailTarget { readonly workstream: string; readonly unitKey: string }

/**
 * The master–detail pane (rail >= 560px): the selected unit's served stages, its need-you verb (to the Inbox)
 * and "Open in Inspector". Never deeper: everything else lives on the Inspector page.
 */
export function RailDetail({ ctx, target, need, taxonomy }: { ctx: PluginContext; target: DetailTarget | null; need: InboxItemV2 | undefined; taxonomy: TaxonomyResponse | null }) {
  if (target === null) return <div className="fc2-rd"><p className="fc2-rail-calm">{'No units in this session yet.'}</p></div>
  return <DetailBody ctx={ctx} target={target} need={need} taxonomy={taxonomy} />
}

function DetailBody({ ctx, target, need, taxonomy }: { ctx: PluginContext; target: DetailTarget; need: InboxItemV2 | undefined; taxonomy: TaxonomyResponse | null }) {
  const { query, paused } = useWorkstreamDetail(ctx, target.workstream)
  return <div className="fc2-rd" aria-label="Selected unit">
    <ScreenState query={query} paused={paused}>
      {ws => {
        const unit = ws.units.find(u => u.key === target.unitKey)
        if (unit === undefined) return <p className="fc2-rail-calm">{'That unit is not in this workstream.'}</p>
        return [
          <div key="h" className="fc2-rd-head">
            <p key="w" className="fc2-rd-ws">{ws.title}</p>
            <h3 key="t" className="fc2-rd-title">{unit.title}</h3>
          </div>,
          <Stages key="s" stages={unit.stage_flow} />,
          need === undefined ? null : <NavLink key="n" className="fc2-btn fc2-btn--pri" href={pageHref({ tab: 'inbox', item: need.id })}>{`${kindLabel(taxonomy, need.kind)} in Inbox`}</NavLink>,
          <NavLink key="i" className="fc2-btn" href={pageHref({ tab: 'workstreams', ws: ws.workstream, unit: unit.key })}>{'Open in Inspector'}</NavLink>,
        ]
      }}
    </ScreenState>
  </div>
}
