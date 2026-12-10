import { InboxCount } from '../inbox/InboxView'
import { WorkView } from '../work/WorkView'
import type { PageTabSpec, TabProps } from './tabSpec'

/** The landing tab: every gate and workstream with the selected one beside it, and the global need-you count. */
export function WorkTab({ ctx }: TabProps) {
  return <WorkView ctx={ctx} />
}

export const WORK_TAB: PageTabSpec = { id: 'work', label: 'Work', shipped: true, Panel: WorkTab, Badge: InboxCount }
