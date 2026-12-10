import { useState } from '../../api/runtime'
import { OverviewTab } from '../dashboard/OverviewTab'
import { useLegacyModels } from './legacyQueries'
import type { PageTabSpec, TabProps } from './tabSpec'

// Insights renders the v1 Overview section unchanged until Unit 4 (`v2-ledger-insights`) replaces it.
export function InsightsTab({ ctx }: TabProps) {
  const [range, setRange] = useState('30d')
  const modelsQ = useLegacyModels(ctx)
  return <OverviewTab ctx={ctx} range={range} setRange={setRange} modelsQ={modelsQ} />
}

export const INSIGHTS_TAB: PageTabSpec = { id: 'insights', label: 'Insights', shipped: true, Panel: InsightsTab }
