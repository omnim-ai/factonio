import type { PluginContext } from '@hermes/plugin-sdk'
import { FactonioSettingsPage } from './FactonioSettingsPage'

// Settings → Plugins → Factonio renders the v1 page unchanged until Unit 5 (`v2-repos-policy-settings`) replaces it.
export function SettingsPage({ ctx }: { ctx: PluginContext }) {
  return <FactonioSettingsPage ctx={ctx} />
}
