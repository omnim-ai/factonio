import type { PluginContext } from '@hermes/plugin-sdk'
import { FactonioSidebar } from '../sidebar/FactonioSidebar'

// The right-rail pane renders the v1 sidebar unchanged until Unit 6 (`v2-rail-beacon-directives`) replaces it.
export function RailPane({ ctx }: { ctx: PluginContext }) {
  return <FactonioSidebar ctx={ctx} />
}
