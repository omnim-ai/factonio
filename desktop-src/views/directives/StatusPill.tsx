import type { PluginContext } from '@hermes/plugin-sdk'
import { revealSidebar } from '../../api/host'
import { useQuery } from '../../api/runtime'
import { statusPillView } from '../../pure/formatters'
import { describeSaveError } from '../../pure/repos'
import type { StatusPayload } from '../../types/domain'

export function StatusPill({ ctx }: { ctx: PluginContext }) {
  const query = useQuery({
    queryKey: ['factonio', 'status'],
    queryFn: () => ctx.rest<StatusPayload>('/status'),
    refetchInterval: 20000
  })
  const isError = !!query.isError
  const v = statusPillView(query.data, isError, isError ? describeSaveError(query.error) : null)
  return <button type="button" className="fc-pill" onClick={revealSidebar} title={v.title} data-state={v.state}>
    <span className={`fc-dot fc-dot-${v.dot}`} />
    <span>{v.label}</span>
  </button>
}
