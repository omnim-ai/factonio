import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import type { PageTab } from '../../api/routes'

/** Page-shell state the not-yet-replaced v1 Ledger needs (global audit inspection over a `?workstream=` scope). */
export interface LegacyPageState {
  readonly openAuditTick: number
  readonly routeWorkstream: string | null
}

export interface TabProps {
  readonly ctx: PluginContext
  readonly legacy: LegacyPageState
}

/** One `/factonio` tab; a tab whose surface is not shipped yet is hidden. Each Unit owns its tab module. */
export interface PageTabSpec {
  readonly id: PageTab
  readonly label: string
  readonly shipped: boolean
  readonly Panel: (props: TabProps) => ReactNode
  /** A served count rendered inside the tab (e.g. the Inbox need-you badge); absent renders nothing. */
  readonly Badge?: (props: { readonly ctx: PluginContext }) => ReactNode
}
