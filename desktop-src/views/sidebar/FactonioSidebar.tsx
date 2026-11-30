import type { PluginContext } from '@hermes/plugin-sdk'
import { host, useValue } from '../../api/runtime'
import { PANE_ID } from '../../pure/constants'
import { ThreadCardsPane } from './ThreadCardsPane'

// Hook-safe visibility wrapper: only mounted when host.paneVisibility exists, so
// ThreadCardsPane's hook order never depends on the host version.
function LiveVisibleThreadCardsPane({ ctx }: { ctx: PluginContext }) {
  const visible = useValue(host.paneVisibility(PANE_ID))
  return <ThreadCardsPane ctx={ctx} visible={visible === true} />
}

export function FactonioSidebar({ ctx }: { ctx: PluginContext }) {
  return typeof host.paneVisibility === 'function'
    ? <LiveVisibleThreadCardsPane ctx={ctx} />
    : <ThreadCardsPane ctx={ctx} visible={true} />
}
