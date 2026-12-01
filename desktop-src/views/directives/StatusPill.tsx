import type { PluginContext } from '@hermes/plugin-sdk'
import { revealSidebar } from '../../api/host'
import { useQuery } from '../../api/runtime'
import { statusPillSummary } from '../../pure/formatters'
import type { StatusPayload } from '../../types/domain'

export function StatusPill({ ctx }: { ctx: PluginContext }) {
  const query = useQuery({
    queryKey: ['factonio', 'status'],
    queryFn: () => ctx.rest<StatusPayload>('/status'),
    refetchInterval: 20000
  })
  const s = statusPillSummary(query.data?.counts)
  return <button type="button" className="fc-pill" onClick={revealSidebar} title="Show Factonio sidebar">
    <span className={`fc-dot fc-dot-${s.dot}`} />
    <span>{s.label}</span>
  </button>
}
