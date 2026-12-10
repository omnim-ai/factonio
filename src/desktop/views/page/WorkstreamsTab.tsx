import { WorkstreamsView } from '../workstreams/WorkstreamsView'
import type { PageTabSpec, TabProps } from './tabSpec'

/** Every live workstream, and the routed Unit Inspector (`?ws=…[&unit=…][&stage=…]`). */
export function WorkstreamsTab({ ctx }: TabProps) {
  return <WorkstreamsView ctx={ctx} />
}

export const WORKSTREAMS_TAB: PageTabSpec = { id: 'workstreams', label: 'Workstreams', shipped: true, Panel: WorkstreamsTab }
