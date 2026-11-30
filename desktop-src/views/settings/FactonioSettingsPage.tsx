import type { PluginContext, UseQueryResult } from '@hermes/plugin-sdk'
import { MODELS_QUERY_KEY, retryQuery } from '../../api/queries'
import { useQuery, useQueryClient } from '../../api/runtime'
import { GovRow } from '../../components/Banner'
import { AlertIcon } from '../../components/Icons'
import type { ModelsStatusPayload } from '../../types/domain'
import { PhaseModelsTable } from './PhaseModelsTable'
import { VerifyPanelStatus } from './VerifyPanelStatus'

function AuxModelsNote() {
  return <p className="fc-aux-note">
    {'Each phase uses an auxiliary model slot. Change models in '}
    <strong>{'Auxiliary Models'}</strong>
    {' (Settings → Model → Auxiliary); Factonio reads them here.'}
  </p>
}

// Compact, non-blocking status for the /models query.
function ModelsQueryStatus({ query }: { query: UseQueryResult<ModelsStatusPayload> }) {
  const queryClient = useQueryClient()
  if (query?.isError) {
    return <div className="fc-alert" role="alert">
      <AlertIcon />
      <span className="fc-alert-body">
        {'Could not load resolved phase models; showing defaults. Configuration links still work.'}
      </span>
      <button type="button" className="fc-btn fc-btn--s" data-action="retry-models" onClick={() => retryQuery(query, queryClient, MODELS_QUERY_KEY)}>
        {'Retry'}
      </button>
    </div>
  }
  if (query?.isLoading) {
    return <div className="fc-settings-err">{'Loading resolved phase models…'}</div>
  }
  return null
}

export function FactonioSettingsPage({ ctx }: { ctx: PluginContext }) {
  const modelsQ = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: () => ctx.rest<ModelsStatusPayload>('/models'),
    refetchInterval: 30000
  })
  const models = modelsQ.data?.models || {}
  const warn = modelsQ.data?.cross_model_warning

  return <div className="fc-settings">
    <AuxModelsNote key="note" />
    {warn ? <GovRow key="warn" kind="model" title="Same vendor" message={String(warn)} /> : null}
    <ModelsQueryStatus key="status" query={modelsQ} />
    <VerifyPanelStatus key="vp" query={modelsQ} />
    <PhaseModelsTable key="models" models={models} />
  </div>
}
