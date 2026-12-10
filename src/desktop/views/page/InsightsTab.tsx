import { InsightsView } from '../insights/InsightsView'
import type { PageTabSpec, TabProps } from './tabSpec'

export function InsightsTab({ ctx }: TabProps) {
  return <InsightsView ctx={ctx} />
}

export const INSIGHTS_TAB: PageTabSpec = { id: 'insights', label: 'Insights', shipped: true, Panel: InsightsTab }
