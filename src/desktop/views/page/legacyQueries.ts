// v1 reads the current Insights / Ledger / Repositories sections still render until their Units replace them.
import type { PluginContext } from '@hermes/plugin-sdk'
import { MODELS_QUERY_KEY, REPOS_QUERY_KEY } from '../../api/queries'
import { useQuery } from '../../api/runtime'
import type { ModelsStatusPayload, ReposPayload } from '../../types/domain'

export const useLegacyModels = (ctx: PluginContext) =>
  useQuery({ queryKey: MODELS_QUERY_KEY, queryFn: () => ctx.rest<ModelsStatusPayload>('/models'), refetchInterval: 30000 })

export const useLegacyRepos = (ctx: PluginContext) =>
  useQuery({ queryKey: REPOS_QUERY_KEY, queryFn: () => ctx.rest<ReposPayload>('/repos'), refetchInterval: 30000 })
