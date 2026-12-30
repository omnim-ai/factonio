// Factonio Desktop UI — strictly public @hermes/plugin-sdk surfaces only.
// Registers:
//  - /factonio page (ROUTES_AREA + SIDEBAR_NAV_AREA + PALETTE_AREA)
//  - Factonio tab in the right sidebar (PANES_AREA, hideable, docked as a tab
//    beside Files; `enforce` re-homes existing installs on boot/reload)
//    + 'Show Factonio Sidebar' palette command
//  - Beacon: need-you / running counts from GET /status.attention; opens the global Inbox popover (STATUSBAR_AREAS.right)
//  - ::your-turn manual step card (TRANSCRIPT_DIRECTIVE_AREA)
//  - Settings → Plugins → Factonio landing page (ctx.registerSettingsPage);
//    Hermes Desktop folds plugin.yaml config_schema underneath as "Agent settings"

import type { PluginContext } from '@hermes/plugin-sdk'
import { revealSidebar } from './api/host'
import { PALETTE_AREA, PANES_AREA, ROUTES_AREA, SIDEBAR_NAV_AREA, STATUSBAR_AREAS, TRANSCRIPT_DIRECTIVE_AREA, host } from './api/runtime'
import { ROUTE_PATH } from './pure/constants'
import { STYLES } from './styles/styles'
import { Beacon } from './views/ambient/Beacon'
import { DecisionCard } from './views/directives/DecisionCard'
import { YourTurnCard } from './views/directives/YourTurnCard'
import type { YourTurnCardProps } from './views/directives/YourTurnCard'
import { FactonioPage } from './views/page/FactonioPage'
import { RailPane } from './views/rail/RailPane'
import { SettingsPage } from './views/settings/SettingsPage'


type Contribution = Parameters<PluginContext['registerMany']>[0][number]

function injectStyles(ctx: PluginContext): void {
  const style = document.createElement('style')
  style.textContent = STYLES
  document.head.appendChild(style)
  ctx.onDispose(() => style.remove())
}

function pageContributions(ctx: PluginContext): Contribution[] {
  return [
    {
      id: 'page',
      area: ROUTES_AREA,
      data: { path: ROUTE_PATH },
      render: () => <FactonioPage ctx={ctx} />
    },
    {
      id: 'nav',
      area: SIDEBAR_NAV_AREA,
      order: 52,
      data: { codicon: 'circuit-board', label: 'Factonio', path: ROUTE_PATH }
    },
    {
      id: 'open',
      area: PALETTE_AREA,
      data: {
        id: 'factonio.open',
        label: 'Open Factonio',
        keywords: ['factonio', 'factory', 'metrics', 'pipeline', 'verify'],
        run: () => host.navigate(ROUTE_PATH)
      }
    },
    {
      id: 'show-pane',
      area: PALETTE_AREA,
      data: {
        id: 'factonio.showPane',
        label: 'Show Factonio Sidebar',
        keywords: ['factonio', 'sidebar', 'pane', 'cards', 'workstreams'],
        run: revealSidebar
      }
    }
  ]
}

function sidebarContributions(ctx: PluginContext): Contribution[] {
  return [
    {
      id: 'pane',
      area: PANES_AREA,
      title: 'Factonio',
      data: {
        placement: 'right',
        width: '320px',
        collapsible: true,
        hideOnly: true,
        dock: { pane: 'files', pos: 'center', enforce: true }
      },
      render: () => <RailPane ctx={ctx} />
    },
    {
      id: 'status-pill',
      area: STATUSBAR_AREAS.right,
      order: 72,
      render: () => <Beacon ctx={ctx} />
    },
    {
      id: 'decision',
      area: TRANSCRIPT_DIRECTIVE_AREA,
      data: { name: 'decision', render: ({ attrs }: YourTurnCardProps) => <DecisionCard ctx={ctx} question={attrs?.['question']} /> }
    },
    {
      id: 'your-turn',
      area: TRANSCRIPT_DIRECTIVE_AREA,
      data: { name: 'your-turn', render: (props: YourTurnCardProps) => <YourTurnCard {...props} ctx={ctx} /> }
    }
  ]
}

export default {
  id: 'factonio',
  name: 'Factonio',
  register(ctx: PluginContext) {
    injectStyles(ctx)
    ctx.registerMany([...pageContributions(ctx), ...sidebarContributions(ctx)])

    // Settings → Plugins → Factonio landing page. Feature-detected for older
    // hosts; config_schema is auto-folded beneath it as "Agent settings".
    ctx.registerSettingsPage?.({
      id: 'settings',
      title: 'Factonio',
      icon: 'circuit-board',
      render: () => <SettingsPage ctx={ctx} />
    })
  }
}
