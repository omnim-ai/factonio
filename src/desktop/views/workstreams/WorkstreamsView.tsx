import type { PluginContext } from '@hermes/plugin-sdk'
import { Inspector } from './Inspector'
import { useWorkstreamsRoute } from './route'
import { WorkstreamsList } from './WorkstreamsList'

/** Workstreams: the global list, or the routed Unit Inspector when `?ws=` names a workstream. */
export function WorkstreamsView({ ctx }: { ctx: PluginContext }) {
  const [route, go] = useWorkstreamsRoute()
  return route.ws === null
    ? <WorkstreamsList ctx={ctx} route={route} go={go} />
    : <Inspector ctx={ctx} ws={route.ws} route={route} go={go} />
}
