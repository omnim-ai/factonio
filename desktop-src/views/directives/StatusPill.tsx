import type { PluginContext } from '@hermes/plugin-sdk'
import { revealSidebar } from '../../api/host'
import { useQuery } from '../../api/runtime'
import type { StatusPayload } from '../../types/domain'

export function StatusPill({ ctx }: { ctx: PluginContext }) {
  const query = useQuery({
    queryKey: ['factonio', 'status'],
    queryFn: () => ctx.rest<StatusPayload>('/status'),
    refetchInterval: 20000
  })
  const c = query.data?.counts || { running: 0, blocked: 0, triage: 0 }
  const active = (c.running || 0) + (c.blocked || 0) + (c.triage || 0)
  const dot = (c.blocked || c.triage) ? 'fc-dot fc-dot-red' : (c.running ? 'fc-dot fc-dot-green' : 'fc-dot fc-dot-muted')
  return <button type="button" className="fc-pill" onClick={revealSidebar} title="Show Factonio sidebar">
    <span className={dot} />
    <span>{active ? `Factonio ${c.running} run · ${c.blocked + c.triage} attn` : 'Factonio idle'}</span>
  </button>
}
